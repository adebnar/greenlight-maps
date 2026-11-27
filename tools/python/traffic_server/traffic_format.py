"""The traffic file the app downloads: <map version>/<Region>.traffic, see docs/TRAFFIC.md."""

import zlib
from typing import Iterable, List, NamedTuple

VERSION = 2

# traffic::SpeedGroup of libs/traffic/speed_groups.hpp.
G0, G1, G2, G3, G4, G5, TEMP_BLOCK = range(7)

# The limits of the decoder of the app, libs/traffic/traffic_info.cpp.
MAX_SEGMENTS_IN_FEATURE = 1 << 15
MAX_SEGMENTS = 1 << 20

_CROWD_FLAG = 0x08
_REVERSE_FLAG = 0x10


class Run(NamedTuple):
    """Consecutive segments of one feature in one direction with one speed group."""

    fid: int
    first: int
    count: int
    reverse: bool
    group: int
    crowd: bool = False


def _varuint(value: int) -> bytes:
    out = bytearray()
    while value >= 0x80:
        out.append((value & 0x7F) | 0x80)
        value >>= 7
    out.append(value)
    return bytes(out)


def encode(runs: Iterable[Run]) -> bytes:
    """Raises ValueError for anything the app would not read."""
    runs = sorted(runs, key=lambda r: (r.fid, r.reverse, r.first))
    body = bytearray()
    prev_fid = 0
    num_segments = 0
    for r in runs:
        if not 0 <= r.fid < 1 << 32:
            raise ValueError(f"Feature id out of range: {r}")
        if r.count < 1 or r.first < 0 or r.first + r.count > MAX_SEGMENTS_IN_FEATURE:
            raise ValueError(f"Segments out of range: {r}")
        if not G0 <= r.group <= TEMP_BLOCK:
            raise ValueError(f"Not a speed group: {r}")
        num_segments += r.count
        body += _varuint(r.fid - prev_fid)
        body += _varuint(r.first)
        body += _varuint(r.count - 1)
        body.append(r.group | (_CROWD_FLAG if r.crowd else 0) | (_REVERSE_FLAG if r.reverse else 0))
        prev_fid = r.fid
    if num_segments > MAX_SEGMENTS:
        raise ValueError(f"Traffic for {num_segments} segments; the app accepts {MAX_SEGMENTS}")
    return zlib.compress(bytes([VERSION]) + _varuint(len(runs)) + bytes(body), 9)


def decode(data: bytes) -> List[Run]:
    """Reads what encode() wrote. It is for tests and diagnostics and does not check its input."""
    raw = zlib.decompress(data)
    pos = 1

    def varuint() -> int:
        nonlocal pos
        value = shift = 0
        while True:
            byte = raw[pos]
            pos += 1
            value |= (byte & 0x7F) << shift
            shift += 7
            if byte < 0x80:
                return value

    if raw[0] != VERSION:
        raise ValueError(f"Version {raw[0]}")
    runs = []
    fid = 0
    for _ in range(varuint()):
        fid += varuint()
        first = varuint()
        count = varuint() + 1
        flags = raw[pos]
        pos += 1
        runs.append(Run(fid, first, count, bool(flags & _REVERSE_FLAG), flags & 0x07, bool(flags & _CROWD_FLAG)))
    return runs
