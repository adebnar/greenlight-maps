"""The incidents file the app downloads: <map version>/<Region>.incidents, see
docs/superpowers/specs/2026-11-29-traffic-project-2b-incidents.md ("The file")."""

import math
import unicodedata
import zlib
from typing import Iterable, List, NamedTuple, Optional, Tuple

VERSION = 1

INCIDENT_CRASH, INCIDENT_STALL, INCIDENT_ROADWORK, INCIDENT_HAZARD = range(4)

MAX_ENTRIES = 1000
MAX_LANES = 16
MAX_STRING_BYTES = 64
MAX_SEGMENT_INDEX = 1 << 15  # exclusive, as in traffic_format.MAX_SEGMENTS_IN_FEATURE

_HAS_SEGMENT = 0x01
_REVERSE = 0x02
_CLOSES = 0x04
_FLAG_MASK = 0x07
_SCALE = 10**5
# The most a file can have once inflated, with every varuint at the 10 bytes decode() reads at most: the header
# (version, time, count) and per incident kind and flags, five varuints, the lanes and four strings.
_MAX_VARUINT = 10
MAX_RAW = 1 + 2 * _MAX_VARUINT + MAX_ENTRIES * (2 + 5 * _MAX_VARUINT + 1 + MAX_LANES + 4 * (1 + MAX_STRING_BYTES))


class Entry(NamedTuple):
    kind: int
    lat: float
    lon: float
    # (feature id, segment index, direction 0/1) or None for an incident that is only a point.
    segment: Optional[Tuple[int, int, int]]
    closes: bool
    reported: int
    # Per travel lane from the left: 0 open, 1 partly blocked, 2 blocked.
    lanes: Tuple[int, ...]
    detail: str
    road: str
    heading: str
    location: str


def clean(text: str) -> str:
    """Text of the feed made safe to show: control and format characters removed (white space among them
    becomes a space), white space collapsed, cut to 64 UTF-8 bytes on a character boundary."""
    kept = []
    for c in text:
        if unicodedata.category(c) in ("Cc", "Cf", "Cs", "Co", "Cn"):
            kept.append(" " if c.isspace() else "")
        else:
            kept.append(c)
    s = " ".join("".join(kept).split())
    return s.encode("utf-8")[:MAX_STRING_BYTES].decode("utf-8", "ignore").rstrip()


def _varuint(value: int) -> bytes:
    out = bytearray()
    while value >= 0x80:
        out.append((value & 0x7F) | 0x80)
        value >>= 7
    out.append(value)
    return bytes(out)


def _coordinate(value: float, offset: int, limit: int) -> int:
    if not isinstance(value, (int, float)) or not math.isfinite(value) or abs(value) > limit:
        raise ValueError(f"Not a coordinate: {value!r}")
    return round((value + offset) * _SCALE)


def _is_int(v: object) -> bool:
    return type(v) is int


def encode(entries: Iterable[Entry], timestamp: int = 0) -> bytes:
    """|timestamp| is when the incidents were made, seconds since the epoch; 0 is not dated. Strings are
    cleaned and cut, lanes beyond 16 dropped. Raises ValueError for anything the app would not read."""
    if not _is_int(timestamp) or not 0 <= timestamp < 1 << 64:
        raise ValueError(f"Not a timestamp: {timestamp!r}")
    entries = list(entries)
    if len(entries) > MAX_ENTRIES:
        raise ValueError(f"{len(entries)} incidents; at most {MAX_ENTRIES}")
    body = bytearray()
    for e in entries:
        if not _is_int(e.kind) or not INCIDENT_CRASH <= e.kind <= INCIDENT_HAZARD:
            raise ValueError(f"Not a kind: {e}")
        if not _is_int(e.reported) or not 0 <= e.reported < 1 << 64:
            raise ValueError(f"Not a time: {e}")
        if any(not _is_int(v) or not 0 <= v <= 2 for v in e.lanes):
            raise ValueError(f"Not a lane: {e}")
        flags = 0
        if e.segment is not None:
            fid, index, direction = e.segment
            if not (_is_int(fid) and _is_int(index) and _is_int(direction)):
                raise ValueError(f"Not a segment: {e}")
            if not 0 <= fid < 1 << 32 or not 0 <= index < MAX_SEGMENT_INDEX or direction not in (0, 1):
                raise ValueError(f"Segment out of range: {e}")
            flags |= _HAS_SEGMENT | (_REVERSE if direction else 0)
        if e.closes:
            if e.segment is None:
                raise ValueError(f"An incident without a segment cannot close it: {e}")
            flags |= _CLOSES
        body += bytes([e.kind, flags])
        body += _varuint(_coordinate(e.lat, 90, 90)) + _varuint(_coordinate(e.lon, 180, 180))
        if e.segment is not None:
            body += _varuint(e.segment[0]) + _varuint(e.segment[1])
        body += _varuint(e.reported)
        lanes = bytes(e.lanes[:MAX_LANES])
        body += bytes([len(lanes)]) + lanes
        for s in (e.detail, e.road, e.heading, e.location):
            b = clean(s).encode("utf-8")
            body += bytes([len(b)]) + b
    return zlib.compress(bytes([VERSION]) + _varuint(timestamp) + _varuint(len(entries)) + bytes(body), 9)


def decode(data: bytes) -> Tuple[int, List[Entry]]:
    """Reads what encode() wrote: (time it was made, incidents). Raises ValueError for anything else."""
    inflater = zlib.decompressobj()
    try:
        # Never more than a file can have: a small stream may inflate to gigabytes.
        raw = inflater.decompress(data, MAX_RAW + 1)
    except zlib.error as e:
        raise ValueError(f"Not zlib: {e}") from e
    if len(raw) > MAX_RAW:
        raise ValueError(f"More than {MAX_RAW} bytes inflated")
    if not inflater.eof:
        raise ValueError("Truncated zlib stream")
    if inflater.unused_data:
        raise ValueError("Bytes after the zlib stream")
    pos = 0

    def take(n: int) -> bytes:
        nonlocal pos
        if pos + n > len(raw):
            raise ValueError("Truncated")
        pos += n
        return raw[pos - n : pos]

    def varuint() -> int:
        value = shift = 0
        while True:
            byte = take(1)[0]
            value |= (byte & 0x7F) << shift
            shift += 7
            if byte < 0x80:
                return value
            if shift >= 70:
                raise ValueError("Varuint too long")

    def string() -> str:
        n = take(1)[0]
        if n > MAX_STRING_BYTES:
            raise ValueError(f"String of {n} bytes")
        try:
            return take(n).decode("utf-8")
        except UnicodeDecodeError as e:
            raise ValueError("Not UTF-8") from e

    if take(1)[0] != VERSION:
        raise ValueError(f"Version {raw[0]}")
    made_at = varuint()
    if made_at >= 1 << 64:
        raise ValueError("Time out of range")
    count = varuint()
    if count > MAX_ENTRIES:
        raise ValueError(f"{count} incidents")
    entries = []
    for _ in range(count):
        kind, flags = take(2)
        if kind > INCIDENT_HAZARD:
            raise ValueError(f"Kind {kind}")
        if flags & ~_FLAG_MASK:
            raise ValueError(f"Flags {flags:#x}")
        if flags & (_CLOSES | _REVERSE) and not flags & _HAS_SEGMENT:
            raise ValueError("Closes or a direction without a segment")
        lat = varuint() / _SCALE - 90
        lon = varuint() / _SCALE - 180
        if not -90 <= lat <= 90 or not -180 <= lon <= 180:
            raise ValueError(f"Coordinates {lat}, {lon}")
        segment = None
        if flags & _HAS_SEGMENT:
            fid, index = varuint(), varuint()
            if fid >= 1 << 32 or index >= MAX_SEGMENT_INDEX:
                raise ValueError("Segment out of range")
            segment = (fid, index, 1 if flags & _REVERSE else 0)
        reported = varuint()
        if reported >= 1 << 64:
            raise ValueError("Time out of range")
        n = take(1)[0]
        if n > MAX_LANES:
            raise ValueError(f"{n} lanes")
        lanes = tuple(take(n))
        if any(v > 2 for v in lanes):
            raise ValueError(f"Lanes {lanes}")
        strings = [string() for _ in range(4)]
        entries.append(Entry(kind, lat, lon, segment, bool(flags & _CLOSES), reported, lanes, *strings))
    if pos != len(raw):
        raise ValueError("Trailing bytes")
    return made_at, entries
