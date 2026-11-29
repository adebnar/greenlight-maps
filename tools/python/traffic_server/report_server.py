"""The HTTP endpoint that takes the anonymous speed reports of the phones.

POST /report with one report as the body; the answer is a status and nothing else: 204 for anything that parsed,
used or not, 400 for what did not, 429 over the rate limit. GET /healthz is the health check. Once a minute the jams
of the evidence go to the bucket as crowd.STATE_NAME, also when there are none: the state is the sign of life.

Privacy is the point. The address of a sender is used for the hash of crowd.Aggregator and for nothing else: nothing
of a request (address, header, path, body) is logged, printed or answered, and the stdlib server's own messages,
which name the peer, are silenced; failures are logged by the type of the exception, never its text, where the text
could hold something of a request.

A report for a region whose road index another thread is reading at that moment is dropped: once per region and
process start, while the first read is under way.
"""

import http.client
import http.server
import io
import ipaddress
import json
import logging
import socket
import sys
import threading
import time
from typing import Callable, Dict, FrozenSet, List, Optional, Tuple

from traffic_server import crowd, roads_index
from traffic_server.roads_index import RoadIndex
from traffic_server.storage import Store

STATE_INTERVAL_S = 60
# The totals line: long, so that on a quiet night a line does not time a single report.
TOTALS_INTERVAL_S = 3600
INDEX_RETRY_S = 600
MAX_INDEX_ENTRIES = 1000
# The whole request (line, headers and body) must arrive within this, and be at most MAX_REQUEST_BYTES. Caddy reads
# it whole before it connects (request_buffers), so for it this is far more than enough.
REQUEST_TIMEOUT_S = 5
# The stdlib's 64 KiB for the request line (414 beyond) and 32 KiB for the headers and the body (431 beyond).
MAX_REQUEST_BYTES = 96 * 1024
# Requests handled at a time, a thread each; a connection beyond them is answered 503 at once and closed. Caddy
# opens at most 32 (max_conns_per_host). More here because a worker is free only after it closed its socket, and
# Caddy may open its next connection as soon as it has the answer: with 32 that one could be refused.
MAX_WORKERS = 40
_READ_BUFFER = 8192
_REFUSED = (b"HTTP/1.1 503 Service Unavailable\r\nServer: traffic-reports\r\nContent-Length: 0\r\n"
            b"Connection: close\r\n\r\n")
SERVER_NAME = "traffic-reports"

log = logging.getLogger(__name__)

_LOOPBACK_V4 = ipaddress.ip_network("127.0.0.0/8")
_LOOPBACK_V6 = ipaddress.ip_address("::1")


class Roads:
    """The road index of a map version and region, read from the store once and kept.

    Only the (version, region) pairs of the manifest (roads_index.MANIFEST_NAME, written by rematch) exist: the
    manifest is read at start and again every INDEX_RETRY_S, and any other pair is None without a request and
    without an entry in a table, so that made-up names in reports cost nothing and cannot crowd out real regions. A
    listed index is read on its first use and kept; one that is missing, unreadable or malformed is None and read
    again after INDEX_RETRY_S. A manifest that is missing, malformed or larger than MAX_INDEX_ENTRIES means no
    regions; one that cannot be read leaves the regions as they were (none at start). Thread-safe; the store is read
    without the lock held.
    """

    def __init__(self, store: Store, clock: Callable[[], float]):
        self._store = store
        self._clock = clock
        self._lock = threading.Lock()
        self._listed: FrozenSet[Tuple[int, str]] = frozenset()
        self._manifest_at: Optional[float] = None
        # What was wrong with the manifest when it was last read, "" if nothing: a change is logged once.
        self._manifest_problem: Optional[str] = None
        self._found: Dict[Tuple[int, str], RoadIndex] = {}
        # Listed key -> until when it is None, after a failed read. A key being read is in it too.
        self._failed: Dict[Tuple[int, str], float] = {}
        self._read_manifest(self._clock())

    def _read_manifest(self, now: float) -> None:
        """Reads the manifest; the caller has set _manifest_at to |now| (under the lock) or is __init__."""
        self._manifest_at = now
        listed: Optional[FrozenSet[Tuple[int, str]]] = None
        try:
            data = self._store.read(roads_index.MANIFEST_NAME)
            if data is None:
                problem = "missing"
                listed = frozenset()
            else:
                listed = roads_index.parse_manifest(data, MAX_INDEX_ENTRIES)
                problem = ""
        except OSError as e:
            problem = f"could not be read: {type(e).__name__}"
        except ValueError as e:
            problem = f"is malformed: {type(e).__name__}"
            listed = frozenset()
        with self._lock:
            if listed is not None:
                self._listed = listed
                self._found = {key: index for key, index in self._found.items() if key in listed}
                self._failed = {key: until for key, until in self._failed.items() if key in listed}
            changed = problem != self._manifest_problem
            self._manifest_problem = problem
            regions = len(self._listed)
        if changed:
            # The type only: the text of an error could have the store's answer in it.
            if problem:
                log.warning("The road manifest %s", problem)
            else:
                log.info("The road manifest lists %d regions", regions)

    def __call__(self, version: int, region: str) -> Optional[RoadIndex]:
        key = (version, region)
        with self._lock:
            now = self._clock()
            due = self._manifest_at is None or not 0 <= now - self._manifest_at < INDEX_RETRY_S
            if due:
                self._manifest_at = now  # taken: another report meanwhile does not read it too
        if due:
            self._read_manifest(now)
        with self._lock:
            if key not in self._listed:
                return None
            index = self._found.get(key)
            if index is not None:
                return index
            until = self._failed.get(key)
            if until is not None and 0 < until - now <= INDEX_RETRY_S:
                return None
            # Taken while it is read: another report for it meanwhile is None, not a second request.
            self._failed[key] = now + INDEX_RETRY_S
        index = self._read(version, region)
        if index is not None:
            with self._lock:
                self._failed.pop(key, None)
                if key in self._listed:
                    self._found[key] = index
        return index

    def _read(self, version: int, region: str) -> Optional[RoadIndex]:
        try:
            data = self._store.read(roads_index.name(version, region))
            return None if data is None else RoadIndex.parse(data)
        except (OSError, ValueError) as e:
            # The type only: the text names the object, and the version and region in its name are from a report.
            log.warning("A road index could not be read: %s", type(e).__name__)
            return None


def _is_loopback(address: str) -> bool:
    try:
        ip = ipaddress.ip_address(address)
    except ValueError:
        return False
    if isinstance(ip, ipaddress.IPv4Address):
        return ip in _LOOPBACK_V4
    return ip == _LOOPBACK_V6


def _canonical(address: str) -> Optional[str]:
    """The text a sender is hashed by: an IPv4 address whole, also one mapped into IPv6; an IPv6 address as its /64,
    without a zone, because a home or a phone has a /64 or more of its own. None if it is not an address."""
    try:
        ip = ipaddress.ip_address(address.split("%", 1)[0])
    except ValueError:
        return None
    if isinstance(ip, ipaddress.IPv6Address):
        if ip.ipv4_mapped is not None:
            return str(ip.ipv4_mapped)
        return str(ipaddress.IPv6Network((ip, 64), strict=False))
    return str(ip)


def sender_address(peer: str, forwarded: List[str], trust_forwarded: bool) -> str:
    """Whom a report is from: the peer, or with |trust_forwarded| and a loopback peer (the proxy on this machine)
    the last entry of the last X-Forwarded-For header, the one that proxy appended; in the form of _canonical. An
    entry that is not an address counts as the peer."""
    if trust_forwarded and forwarded and _is_loopback(peer):
        chosen = _canonical(forwarded[-1].split(",")[-1].strip())
        if chosen is not None:
            return chosen
    canonical = _canonical(peer)
    return canonical if canonical is not None else peer


class _BoundedReader(io.RawIOBase):
    """The socket of a request, read until a deadline and up to a number of bytes: TimeoutError after the deadline
    (the stdlib handler drops the connection for it), HTTPException beyond the bytes (431 in the headers)."""

    def __init__(self, sock: socket.socket, deadline: float, max_bytes: int):
        self._sock = sock
        self._deadline = deadline
        self._left = max_bytes

    def readable(self) -> bool:
        return True

    def readinto(self, buffer) -> int:
        remaining = self._deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("the request took too long")
        if self._left <= 0:
            raise http.client.HTTPException("the request is too large")
        timeout = self._sock.gettimeout()
        self._sock.settimeout(remaining)
        try:
            n = self._sock.recv_into(buffer, min(len(buffer), self._left))
        finally:
            self._sock.settimeout(timeout)  # the answer is written with the handler's own timeout
        self._left -= n
        return n


class ReportServer(http.server.ThreadingHTTPServer):
    daemon_threads = True
    # The stdlib's 5 refuses connections in a burst, and the phone does not retry.
    request_queue_size = 128

    def __init__(self, address: Tuple[str, int], handler: type):
        if ":" in address[0]:
            self.address_family = socket.AF_INET6
        # Around every use of the aggregator, which is not thread-safe.
        self.lock = threading.Lock()
        self._workers = threading.BoundedSemaphore(MAX_WORKERS)
        super().__init__(address, handler)

    def process_request(self, request, client_address) -> None:
        if not self._workers.acquire(blocking=False):
            # In the serving thread, so without waiting for the client: the answer fits in the socket's buffer.
            try:
                request.settimeout(0)
                request.send(_REFUSED)
            except OSError:
                pass
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except BaseException:
            self._workers.release()
            raise

    def process_request_thread(self, request, client_address) -> None:
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._workers.release()

    def handle_error(self, request, client_address) -> None:
        # The default prints the peer address and a traceback to stderr.
        log.warning("A connection failed: %s", sys.exc_info()[0].__name__)


def make_server(host: str, port: int, aggregator: crowd.Aggregator, clock: Callable[[], float],
                trust_forwarded: bool, roads: Optional[Callable[[int, str], object]] = None) -> ReportServer:
    """The server; run() serves it. |roads|, the one of the aggregator, is asked before the lock is taken, so that
    reading an index from the bucket does not hold up the reports of other regions."""

    timeout_s = REQUEST_TIMEOUT_S
    max_bytes = MAX_REQUEST_BYTES

    class Handler(http.server.BaseHTTPRequestHandler):
        timeout = timeout_s

        def setup(self) -> None:
            # The stdlib has no hook for its reads but setup(), where StreamRequestHandler makes rfile: replaced here
            # by one that bounds the time and the bytes of the whole request (its own timeout is per recv only).
            super().setup()
            self.rfile.close()
            self.rfile = io.BufferedReader(_BoundedReader(self.connection, time.monotonic() + timeout_s, max_bytes),
                                           _READ_BUFFER)

        def version_string(self) -> str:
            return SERVER_NAME

        def log_message(self, format, *args) -> None:
            # Every message of the stdlib handler names the peer, and some the request line.
            pass

        def log_error(self, format, *args) -> None:
            pass

        def send_error(self, code: int, message: Optional[str] = None, explain: Optional[str] = None) -> None:
            # Without the HTML page of the default. 501 is what the stdlib says to a method it has no do_ for.
            self.close_connection = True
            if self.request_version == "HTTP/0.9":  # a request line that did not parse; HTTP/0.9 has no status
                self.request_version = "HTTP/1.0"
            if code == 501:
                self._answer(405, allow=self._allowed())
            else:
                self._answer(code)

        def _answer(self, status: int, allow: Optional[str] = None) -> None:
            self.send_response(status)
            if status != 204:  # RFC 9110: no Content-Length in a 204
                self.send_header("Content-Length", "0")
            if allow:
                self.send_header("Allow", allow)
            self.end_headers()

        def _path(self) -> str:
            return self.path.split("?", 1)[0]

        def do_GET(self) -> None:
            path = self._path()
            if path == "/healthz":
                self._answer(200)
            elif path == "/report":
                self._answer(405, allow="POST")
            else:
                self._answer(404)

        def _body(self) -> Optional[bytes]:
            """The body, or None if its length is not a plain number of at most crowd.MAX_BODY bytes."""
            if self.headers.get_all("Transfer-Encoding"):
                return None
            lengths = self.headers.get_all("Content-Length") or []
            if len(lengths) != 1:
                return None
            text = lengths[0].strip()
            if not text.isascii() or not text.isdigit() or len(text) > 6 or int(text) > crowd.MAX_BODY:
                return None
            length = int(text)
            body = self.rfile.read(length)
            return body if len(body) == length else None

        def do_POST(self) -> None:
            if self._path() != "/report":
                return self._answer(404)
            body = self._body()
            report = crowd.parse_report(body) if body is not None else None
            if report is None:
                self.close_connection = True
                return self._answer(400)
            address = sender_address(self.client_address[0], self.headers.get_all("X-Forwarded-For") or [],
                                     trust_forwarded)
            try:
                if roads is not None:
                    roads(report.version, report.region)
                with self.server.lock:
                    status = aggregator.add(address, report, clock())
            except Exception as e:
                # The type only: the text of an unexpected error might have anything in it.
                log.error("A report failed: %s", type(e).__name__)
                status = 500
            self._answer(status)

        def _allowed(self) -> str:
            return "GET" if self._path() == "/healthz" else "POST"

        def _not_allowed(self) -> None:
            self._answer(405, allow=self._allowed())

        do_PUT = do_DELETE = do_PATCH = do_HEAD = do_OPTIONS = _not_allowed

    return ReportServer((host, port), Handler)


def write_state(aggregator: crowd.Aggregator, store: Store, now: float, lock: threading.Lock) -> None:
    """Writes the jams of |aggregator| as crowd.STATE_NAME. A failure is logged, not raised."""
    try:
        with lock:
            state = aggregator.state(now)
        data = json.dumps(state, separators=(",", ":")).encode("utf-8")
        store.write(crowd.STATE_NAME, data, "application/json", "no-store")
    except OSError as e:
        # The store's text, of the fixed crowd.STATE_NAME and its answer; nothing of a request is in it.
        log.warning("The state was not written: %s: %s", type(e).__name__, e)
        return
    except Exception as e:
        # The type only: the text of a key error of the evidence would have a sender's hash in it.
        log.error("The state was not written: %s", type(e).__name__)
        return
    log.debug("State written: %d regions with jams", len(state["regions"]))


def log_totals(aggregator: crowd.Aggregator, lock: threading.Lock) -> None:
    """One line of the totals of |aggregator| since the last one: numbers only."""
    with lock:
        t = aggregator.take_totals()
    log.info("Totals since the last line: %d reports taken, %d used, %d answered 429, %d for an unknown region or map "
             "version, %d unused for other reasons; now %d evidence entries, %d senders with evidence, %d senders "
             "rate counted", t["taken"], t["used"], t["limited"], t["unknown"], t["unused"], t["entries"],
             t["senders"], t["rate_counted"])


def run(server: ReportServer, aggregator: crowd.Aggregator, store: Store, clock: Callable[[], float],
        stop: threading.Event) -> None:
    """Serves, writes the state every STATE_INTERVAL_S and logs the totals every TOTALS_INTERVAL_S until |stop| is
    set. Nothing is written on the way out: a state written then would look like a sign of life of a server that is
    gone. For the same reason it ends, without |stop|, when the serving thread is gone."""
    failure: List[str] = []

    def serve() -> None:
        try:
            server.serve_forever()
        except Exception as e:  # by the default hook it would be a traceback on stderr
            failure.append(type(e).__name__)

    thread = threading.Thread(target=serve, name="reports", daemon=True)
    thread.start()
    log.info("Taking reports on port %d", server.server_address[1])
    totals_at = clock()
    try:
        while not stop.wait(STATE_INTERVAL_S):
            if not thread.is_alive():
                log.error("The server stopped serving: %s; no more state is written", failure[0] if failure else "")
                break
            write_state(aggregator, store, clock(), server.lock)
            now = clock()
            if not 0 <= now - totals_at < TOTALS_INTERVAL_S:
                log_totals(aggregator, server.lock)
                totals_at = now
    finally:
        if thread.is_alive():
            server.shutdown()  # waits for serve_forever, so only while it runs
            thread.join()
        server.server_close()
        log.info("Stopped taking reports")
