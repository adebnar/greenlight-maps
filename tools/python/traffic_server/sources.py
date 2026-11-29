"""Reading the feeds: a file or an http(s) URL, within bounds of size and time. read() is for the configuration of
match and rematch (metro_config.xml, 3.7 MB unpacked); the feeds of every cycle have their own, smaller bounds."""

import gzip
import http.client
import io
import time
import urllib.error
import urllib.parse
import urllib.request
import zlib
from typing import Callable, List, NamedTuple, Optional, Tuple

from traffic_server import incident_files, mndot, runs

# Says what the client is; nothing about who runs it.
USER_AGENT = "traffic-server/1"
TIMEOUT_S = 20
# metro_config.xml is 516,832 bytes, 3,719,674 unpacked (2026-11-27).
MAX_DOWNLOAD = 8 << 20

# A feed is read whole within a deadline: a server that answers slowly, or a byte at a time, must not hold back the
# cycle. The deadline is checked between reads of the socket, each of which waits at most the time left (and never
# more than the socket timeout): past the connection, the read ends at the deadline.
#
# The samples: 14,598 bytes, 99,331 unpacked, 1,815 stations on 2026-11-27 19:05Z. The bounds are about 70 and 20
# times that, and the parser keeps no tree (mndot.parse_samples), so a feed at the bounds costs a few MiB at most.
SAMPLES_DEADLINE_S = 10.0
SAMPLES_SOCKET_TIMEOUT_S = 5.0
SAMPLES_MAX_BYTES = 1 << 20
SAMPLES_MAX_INFLATED = 2 << 20
# The incidents are read after the speeds, in the same cycle. The feed is a few kilobytes (833 bytes on 2026-11-29,
# 8 incidents).
INCIDENTS_DEADLINE_S = 5.0
INCIDENTS_SOCKET_TIMEOUT_S = 2.0
INCIDENTS_MAX_BYTES = 1 << 20
INCIDENTS_MAX_INFLATED = 4 << 20
_BLOCK = 1 << 14


class _Bounds(NamedTuple):
    what: str  # "The samples", for the messages
    deadline_s: float
    socket_timeout_s: float
    max_bytes: int
    max_inflated: int


_SAMPLES = _Bounds("The samples", SAMPLES_DEADLINE_S, SAMPLES_SOCKET_TIMEOUT_S, SAMPLES_MAX_BYTES, SAMPLES_MAX_INFLATED)
_INCIDENTS = _Bounds("The incidents", INCIDENTS_DEADLINE_S, INCIDENTS_SOCKET_TIMEOUT_S, INCIDENTS_MAX_BYTES,
                     INCIDENTS_MAX_INFLATED)


class _SameHostRedirects(urllib.request.HTTPRedirectHandler):
    """Follows a redirect only to the same scheme and host (and port): a feed cannot send the publisher to another
    server, nor from https to http. Any other redirect is the HTTPError of its status, an OSError."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        old, new = urllib.parse.urlsplit(req.full_url), urllib.parse.urlsplit(newurl)
        if (new.scheme, new.netloc) != (old.scheme, old.netloc):
            return None
        return super().redirect_request(req, fp, code, msg, headers, newurl)


# The opener of the feeds: urllib's default, without redirects to another host.
_open = urllib.request.build_opener(_SameHostRedirects()).open


def _is_url(source: str) -> bool:
    return source.startswith(("http://", "https://"))


def read(source: str, etag: Optional[str] = None) -> Tuple[Optional[bytes], Optional[str]]:
    """Reads a file or an http(s) URL. Returns (None, etag) if the URL has not changed since |etag|.

    Raises OSError if the source cannot be read and ValueError if it is not what it should be.
    """
    if not _is_url(source):
        with open(source, "rb") as f:
            data = f.read()
    else:
        request = urllib.request.Request(source, headers={"User-Agent": USER_AGENT})
        if etag:
            request.add_header("If-None-Match", etag)
        try:
            with _open(request, timeout=TIMEOUT_S) as response:
                data = response.read(MAX_DOWNLOAD + 1)
                etag = response.headers.get("ETag")
        except urllib.error.HTTPError as e:
            e.close()  # it holds the response
            if e.code == 304:
                return None, etag
            raise
        except http.client.HTTPException as e:
            # A connection that broke in the middle, or a server that does not speak HTTP: not OSErrors by themselves.
            raise OSError(f"{source}: {type(e).__name__}: {e}") from e
        if len(data) > MAX_DOWNLOAD:
            raise ValueError(f"{source} is larger than {MAX_DOWNLOAD} bytes")
    if data[:2] == b"\x1f\x8b":
        try:
            with gzip.GzipFile(fileobj=io.BytesIO(data)) as f:
                data = f.read(MAX_DOWNLOAD + 1)
        except (EOFError, zlib.error) as e:
            # A download that ended early. (gzip.BadGzipFile is an OSError already.)
            raise ValueError(f"{source} is not a complete gzip file: {e}") from e
        if len(data) > MAX_DOWNLOAD:
            raise ValueError(f"{source} unpacks to more than {MAX_DOWNLOAD} bytes")
    return data, etag


def _set_timeout(response, timeout_s: float) -> None:
    """The timeout of the socket under an http.client.HTTPResponse, which urllib does not offer to change."""
    sock = getattr(getattr(getattr(response, "fp", None), "raw", None), "_sock", None)
    if sock is not None:
        sock.settimeout(timeout_s)


def _fetch(source: str, etag: Optional[str], bounds: _Bounds, clock: Callable[[], float],
           opener) -> Tuple[Optional[bytes], Optional[str]]:
    """A feed, a file or an http(s) URL, unpacked if it is gzip, within |bounds|: (None, etag) if the URL has not
    changed since |etag|. TimeoutError after the deadline, ValueError beyond the sizes, OSError otherwise."""
    started = clock()
    opener = opener or _open
    if not _is_url(source):
        with open(source, "rb") as f:
            data = f.read(bounds.max_bytes + 1)
    else:
        request = urllib.request.Request(source, headers={"User-Agent": USER_AGENT})
        if etag:
            request.add_header("If-None-Match", etag)
        blocks = []
        size = 0
        try:
            with opener(request, timeout=min(bounds.socket_timeout_s, bounds.deadline_s)) as response:
                etag = response.headers.get("ETag")
                # read1(): what one read of the socket gives. read(n) waits for all n bytes, and a server that
                # sends a byte at a time below the socket timeout would never let it look at the clock.
                read_block = getattr(response, "read1", response.read)
                while True:
                    left = bounds.deadline_s - (clock() - started)
                    if left <= 0:
                        raise TimeoutError(f"{bounds.what} took more than {bounds.deadline_s} s")
                    _set_timeout(response, min(bounds.socket_timeout_s, left))
                    block = read_block(_BLOCK)
                    if not block:
                        break
                    size += len(block)
                    if size > bounds.max_bytes:
                        break
                    blocks.append(block)
        except urllib.error.HTTPError as e:
            e.close()  # it holds the response
            if e.code == 304 and etag:
                return None, etag
            raise
        except http.client.HTTPException as e:
            raise OSError(f"{source}: {type(e).__name__}") from None
        data = b"".join(blocks) + (b"?" if size > bounds.max_bytes else b"")
    if len(data) > bounds.max_bytes:
        raise ValueError(f"{bounds.what} are larger than {bounds.max_bytes} bytes")
    if data[:2] == b"\x1f\x8b":
        inflater = zlib.decompressobj(wbits=16 + zlib.MAX_WBITS)
        try:
            data = inflater.decompress(data, bounds.max_inflated + 1)
        except zlib.error as e:
            raise ValueError(f"{bounds.what} are not gzip: {e}") from None
        if len(data) > bounds.max_inflated:
            raise ValueError(f"{bounds.what} unpack to more than {bounds.max_inflated} bytes")
        if not inflater.eof:
            raise ValueError(f"{bounds.what} are not a complete gzip file")
    return data, etag


def sample_reader(source: str, clock: Callable[[], float] = time.monotonic,
                  opener=None) -> Callable[[], Optional[runs.Sample]]:
    """The function that reads the next sample, within SAMPLES_DEADLINE_S (TimeoutError after it); it returns None if
    the feed has not changed."""
    etag: Optional[str] = None

    def read_sample() -> Optional[runs.Sample]:
        nonlocal etag
        data, new_etag = _fetch(source, etag, _SAMPLES, clock, opener)
        if data is None:
            return None
        timestamp, _, speeds = mndot.parse_samples(io.BytesIO(data))
        # Only now: with the ETag of a body that could not be read, the server would answer
        # "not modified" until the feed changes, and we would never ask for that body again.
        etag = new_etag
        return timestamp, speeds

    return read_sample


def incidents_reader(
    source: str,
    deadline_s: float = INCIDENTS_DEADLINE_S,
    clock: Callable[[], float] = time.monotonic,
    opener=None,
) -> incident_files.Feed:
    """The function that reads the incidents feed, whole every time (it is a few kilobytes), within |deadline_s|:
    TimeoutError after it."""
    bounds = _INCIDENTS._replace(deadline_s=deadline_s)

    def read_feed() -> Tuple[int, List[mndot.Incident]]:
        data, _ = _fetch(source, None, bounds, clock, opener)
        return mndot.parse_incidents(io.BytesIO(data))

    return read_feed
