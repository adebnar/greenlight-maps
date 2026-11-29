"""Reading the feeds: a file or an http(s) URL, within bounds of size and time."""

import gzip
import http.client
import io
import time
import urllib.error
import urllib.request
import zlib
from typing import Callable, List, Optional, Tuple

from traffic_server import incidents, mndot, runs

# Says what the client is; nothing about who runs it.
USER_AGENT = "traffic-server/1"
TIMEOUT_S = 20
# The feed is a few hundred kilobytes; anything much larger is not the feed.
MAX_DOWNLOAD = 8 << 20

# The incidents are read after the speeds, in the same cycle: a server that answers slowly, or a byte at a time, must
# not hold back the traffic files. The deadline is checked between reads of the socket, each of which waits at most
# the time left (and never more than the socket timeout): past the connection, the read ends at the deadline.
INCIDENTS_DEADLINE_S = 5.0
INCIDENTS_SOCKET_TIMEOUT_S = 2.0
# The feed is a few kilobytes (833 bytes on 2026-11-29, 8 incidents).
INCIDENTS_MAX_BYTES = 1 << 20
INCIDENTS_MAX_INFLATED = 4 << 20
_BLOCK = 1 << 14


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
            with urllib.request.urlopen(request, timeout=TIMEOUT_S) as response:
                data = response.read(MAX_DOWNLOAD + 1)
                etag = response.headers.get("ETag")
        except urllib.error.HTTPError as e:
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


def sample_reader(source: str) -> Callable[[], Optional[runs.Sample]]:
    """The function that reads the next sample; it returns None if the feed has not changed."""
    etag: Optional[str] = None

    def read_sample() -> Optional[runs.Sample]:
        nonlocal etag
        data, new_etag = read(source, etag)
        if data is None:
            return None
        timestamp, _, speeds = mndot.parse_samples(io.BytesIO(data))
        # Only now: with the ETag of a body that could not be read, the server would answer
        # "not modified" until the feed changes, and we would never ask for that body again.
        etag = new_etag
        return timestamp, speeds

    return read_sample


def _set_timeout(response, timeout_s: float) -> None:
    """The timeout of the socket under an http.client.HTTPResponse, which urllib does not offer to change."""
    sock = getattr(getattr(getattr(response, "fp", None), "raw", None), "_sock", None)
    if sock is not None:
        sock.settimeout(timeout_s)


def _read_incidents(source: str, deadline_s: float, clock: Callable[[], float], opener) -> bytes:
    started = clock()
    if not _is_url(source):
        with open(source, "rb") as f:
            data = f.read(INCIDENTS_MAX_BYTES + 1)
    else:
        request = urllib.request.Request(source, headers={"User-Agent": USER_AGENT})
        blocks = []
        size = 0
        try:
            with opener(request, timeout=min(INCIDENTS_SOCKET_TIMEOUT_S, deadline_s)) as response:
                # read1(): what one read of the socket gives. read(n) waits for all n bytes, and a server that
                # sends a byte at a time below the socket timeout would never let it look at the clock.
                read_block = getattr(response, "read1", response.read)
                while True:
                    left = deadline_s - (clock() - started)
                    if left <= 0:
                        raise TimeoutError(f"The incidents took more than {deadline_s} s")
                    _set_timeout(response, min(INCIDENTS_SOCKET_TIMEOUT_S, left))
                    block = read_block(_BLOCK)
                    if not block:
                        break
                    size += len(block)
                    if size > INCIDENTS_MAX_BYTES:
                        break
                    blocks.append(block)
        except http.client.HTTPException as e:
            raise OSError(f"{source}: {type(e).__name__}") from None
        data = b"".join(blocks) + (b"?" if size > INCIDENTS_MAX_BYTES else b"")
    if len(data) > INCIDENTS_MAX_BYTES:
        raise ValueError(f"The incidents are larger than {INCIDENTS_MAX_BYTES} bytes")
    if data[:2] == b"\x1f\x8b":
        inflater = zlib.decompressobj(wbits=16 + zlib.MAX_WBITS)
        try:
            data = inflater.decompress(data, INCIDENTS_MAX_INFLATED + 1)
        except zlib.error as e:
            raise ValueError(f"The incidents are not gzip: {e}") from None
        if len(data) > INCIDENTS_MAX_INFLATED:
            raise ValueError(f"The incidents unpack to more than {INCIDENTS_MAX_INFLATED} bytes")
        if not inflater.eof:
            raise ValueError("The incidents are not a complete gzip file")
    return data


def incidents_reader(
    source: str,
    deadline_s: float = INCIDENTS_DEADLINE_S,
    clock: Callable[[], float] = time.monotonic,
    opener=urllib.request.urlopen,
) -> incidents.Feed:
    """The function that reads the incidents feed, whole every time (it is a few kilobytes), within |deadline_s|:
    TimeoutError after it."""

    def read_feed() -> Tuple[int, List[mndot.Incident]]:
        return mndot.parse_incidents(io.BytesIO(_read_incidents(source, deadline_s, clock, opener)))

    return read_feed
