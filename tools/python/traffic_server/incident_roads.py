"""The roads incidents are placed on: the motorway and trunk roads of a map file, links included, with their points.

rematch writes one object per map version and region, roads/<version>/<Region>.incident_roads.json.gz, beside the
road index; the publisher reads it (see Cache) and incidents.place() looks up segments in it. The object is

  gzip of {"version": 1, "roads": [[fid, oneway, link, ref, [lat, lon, lat, lon, ...]], ...]}

ordered by feature id, with the coordinates as integers of 1e-5 degrees (about a metre). Segment i of a road goes
from point i to point i + 1, as in the map file; "direction 0" is that order.
"""

import array
import gzip
import hashlib
import io
import json
import logging
import math
import zlib
from typing import Callable, Dict, Iterable, List, Optional, Set, Tuple

from traffic_server import matcher

VERSION = 1
SUFFIX = ".incident_roads.json.gz"
PREFIX = "roads/"
CONTENT_TYPE = "application/gzip"
_CLASSES = ("motorway", "trunk")
SCALE = 10**5
# The largest of Minnesota, Minneapolis, is 1.76 MB inflated: this is 4.8 times that. A larger one is refused before
# it is parsed (one of 30 MB would take 20 s and 300 MB to parse).
MAX_INFLATED = 8 << 20
# The longest segment of the four regions of Minnesota is 5.3 km (Rochester), and every point is within 333 km of the
# middle of its region (North). An object with a longer segment or a point farther away is broken: refused before its
# grid is built, which takes cells in proportion to the length of the segments.
MAX_SEGMENT_M = 20_000.0
MAX_SPREAD_M = 1_000_000.0
# A segment of MAX_SEGMENT_M takes at most 4 cells per piece of CELL_M / 2: never more than this.
MAX_CELLS_PER_SEGMENT = 400
MAX_SEGMENTS_IN_FEATURE = 1 << 15
# The cells of the search grid, in metres. A road is in every cell its segments come within REACH_M of.
CELL_M = 500.0
REACH_M = 40.0

log = logging.getLogger(__name__)

Key = Tuple[int, str]
# What Cache.get() tells of a region without an object.
MISSING = "MissingIncidentRoads"
# How often Cache reads an object again: the interval of the match files of the serverless publisher.
TTL_S = 600


def name(version: int, region: str) -> str:
    return f"{PREFIX}{version}/{region}{SUFFIX}"


def build(roads: List[matcher.Road]) -> bytes:
    """The object for the roads of a map file. The same roads give the same bytes (a feature once, by its id)."""
    rows = []
    seen = set()
    for road in sorted(roads, key=lambda r: r.fid):
        if road.cls not in _CLASSES or len(road.points) < 2 or road.fid in seen:
            continue
        seen.add(road.fid)
        coords = []
        for lat, lon in road.points:
            coords += [round(lat * SCALE), round(lon * SCALE)]
        rows.append([road.fid, int(road.oneway), int(road.link), road.ref, coords])
    text = json.dumps({"version": VERSION, "roads": rows}, separators=(",", ":"))
    out = io.BytesIO()
    # mtime 0: the bytes depend on the roads only, so that rematch writes them only when they change.
    with gzip.GzipFile(fileobj=out, mode="wb", compresslevel=9, mtime=0) as f:
        f.write(text.encode("utf-8"))
    return out.getvalue()


class Roads:
    """The parsed object: per road its feature id, one-way flag, link flag, ref and points (a flat array of
    lat, lon in 1e-5 degrees), and a grid of the roads near every cell.

    The grid is in metres in a projection about the middle latitude of the region: x = lon * kx, y = lat * k. Raises
    ValueError for a segment that would need more than MAX_CELLS_PER_SEGMENT cells.
    """

    __slots__ = ("fids", "oneway", "link", "refs", "points", "kx", "grid")

    def __init__(self, rows: Iterable[Tuple[int, bool, bool, str, "array.array[int]"]], middle_lat: float = 0.0):
        self.fids: List[int] = []
        self.oneway: List[bool] = []
        self.link: List[bool] = []
        self.refs: List[str] = []
        self.points: List["array.array[int]"] = []
        for fid, oneway, link, ref, points in rows:
            self.fids.append(fid)
            self.oneway.append(oneway)
            self.link.append(link)
            self.refs.append(ref)
            self.points.append(points)
        self.kx = matcher.M_PER_DEG * math.cos(math.radians(middle_lat))
        grid: Dict[Tuple[int, int], List[int]] = {}
        for index, p in enumerate(self.points):
            cells = set()
            xy = [self.xy(p[i], p[i + 1]) for i in range(0, len(p), 2)]
            for (x0, y0), (x1, y1) in zip(xy, xy[1:]):
                # In pieces of half a cell, each with the cells of its box: in proportion to the length, not the box.
                pieces = max(1, math.ceil(math.hypot(x1 - x0, y1 - y0) / (CELL_M / 2)))
                if pieces * 4 > MAX_CELLS_PER_SEGMENT:
                    raise ValueError("Not incident roads: a segment too long")
                for k in range(pieces):
                    ax, ay = x0 + (x1 - x0) * k / pieces, y0 + (y1 - y0) * k / pieces
                    bx, by = x0 + (x1 - x0) * (k + 1) / pieces, y0 + (y1 - y0) * (k + 1) / pieces
                    for cx in range(int((min(ax, bx) - REACH_M) // CELL_M), int((max(ax, bx) + REACH_M) // CELL_M) + 1):
                        for cy in range(int((min(ay, by) - REACH_M) // CELL_M),
                                        int((max(ay, by) + REACH_M) // CELL_M) + 1):
                            cells.add((cx, cy))
            for cell in cells:
                grid.setdefault(cell, []).append(index)
        self.grid: Dict[Tuple[int, int], Tuple[int, ...]] = {cell: tuple(v) for cell, v in grid.items()}

    def xy(self, lat_e5: float, lon_e5: float) -> Tuple[float, float]:
        """Metres in the local projection of a point in 1e-5 degrees."""
        return lon_e5 / SCALE * self.kx, lat_e5 / SCALE * matcher.M_PER_DEG

    def near(self, lat: float, lon: float) -> Tuple[int, ...]:
        """The indexes of the roads that may have a segment within REACH_M of the point."""
        return self.grid.get(self._cell(lat, lon), ())

    def around(self, lat: float, lon: float, reach_m: float) -> Set[int]:
        """The indexes of the roads that may have a segment within |reach_m| of the point."""
        cx, cy = self._cell(lat, lon)
        reach = int(reach_m // CELL_M) + 1
        found: Set[int] = set()
        for dx in range(-reach, reach + 1):
            for dy in range(-reach, reach + 1):
                found.update(self.grid.get((cx + dx, cy + dy), ()))
        return found

    def _cell(self, lat: float, lon: float) -> Tuple[int, int]:
        x, y = self.xy(lat * SCALE, lon * SCALE)
        return int(x // CELL_M), int(y // CELL_M)


def _int(value: object, low: int, high: int) -> int:
    if type(value) is not int or not low <= value < high:
        raise ValueError("not a number in range")
    return value


def _inflate(data: bytes) -> bytes:
    """The gzip stream |data| inflated, in pieces: never more than MAX_INFLATED and a piece in memory before it is
    refused. (GzipFile.read(n) allocates n bytes at once; one decompress() call grows its buffer by doubling.)"""
    inflater = zlib.decompressobj(wbits=16 + zlib.MAX_WBITS)
    pieces: List[bytes] = []
    size = 0
    rest = data
    while True:
        piece = inflater.decompress(rest, 1 << 20)
        size += len(piece)
        if size > MAX_INFLATED:
            raise ValueError("too large")
        pieces.append(piece)
        rest = inflater.unconsumed_tail
        if inflater.eof or (not rest and not piece):
            break
    if not inflater.eof or inflater.unused_data:
        raise ValueError("not one whole gzip stream")
    return b"".join(pieces)


def parse(data: bytes) -> Roads:
    """Reads what build() wrote; ValueError for anything else."""
    try:
        text = _inflate(data)
        doc = json.loads(text.decode("utf-8"))
        if type(doc) is not dict or doc.get("version") != VERSION or type(doc.get("roads")) is not list:
            raise ValueError(f"not of version {VERSION}")
        rows = []
        seen = set()
        for row in doc["roads"]:
            if type(row) is not list or len(row) != 5 or type(row[3]) is not str or type(row[4]) is not list:
                raise ValueError("not a road")
            fid = _int(row[0], 0, 1 << 32)
            oneway, link = _int(row[1], 0, 2), _int(row[2], 0, 2)
            coords = row[4]
            if len(coords) % 2 or not 4 <= len(coords) <= 2 * (MAX_SEGMENTS_IN_FEATURE + 1) or fid in seen:
                raise ValueError("not a road")
            seen.add(fid)
            for i, c in enumerate(coords):
                _int(c, -90 * SCALE if i % 2 == 0 else -180 * SCALE, (90 if i % 2 == 0 else 180) * SCALE + 1)
            rows.append((fid, oneway == 1, link == 1, row[3], array.array("i", coords)))
        middle_lat = _check_extent(rows)
    except (zlib.error, ValueError, UnicodeDecodeError, RecursionError) as e:
        raise ValueError(f"Not incident roads: {type(e).__name__}: {e}"[:200]) from None
    return Roads(rows, middle_lat)


def _check_extent(rows: List[Tuple[int, bool, bool, str, "array.array[int]"]]) -> float:
    """The median latitude in degrees; ValueError for a segment longer than MAX_SEGMENT_M or a point farther than
    MAX_SPREAD_M from the median point."""
    lats = sorted(p[i] for *_, p in rows for i in range(0, len(p), 2))
    lons = sorted(p[i] for *_, p in rows for i in range(1, len(p), 2))
    if not lats:
        return 0.0
    mlat, mlon = lats[len(lats) // 2], lons[len(lons) // 2]
    kx = matcher.M_PER_DEG / SCALE * math.cos(math.radians(mlat / SCALE))
    ky = matcher.M_PER_DEG / SCALE
    for *_, p in rows:
        for i in range(0, len(p), 2):
            if math.hypot((p[i + 1] - mlon) * kx, (p[i] - mlat) * ky) > MAX_SPREAD_M:
                raise ValueError("a point far from the others")
            if i >= 2 and math.hypot((p[i + 1] - p[i - 1]) * kx, (p[i] - p[i - 2]) * ky) > MAX_SEGMENT_M:
                raise ValueError("a segment too long")
    return mlat / SCALE


class Cache:
    """The parsed roads of every region, read with |read(key)| (None: there is no such object).

    The objects are read again every |ttl_s|, the interval of the match files: the bytes are compared by hash and
    parsed only when they changed. An object that cannot be read or parsed keeps the roads it had (none at first);
    one that is gone drops them. Both are tried again after |ttl_s| and are told by get() until they are right.
    """

    def __init__(self, read: Callable[[Key], Optional[bytes]], ttl_s: float = TTL_S):
        self._read = read
        self._ttl_s = ttl_s
        self._roads: Dict[Key, Roads] = {}
        self._digests: Dict[Key, str] = {}
        # Key -> when it was last read.
        self._at: Dict[Key, float] = {}
        # Key -> what is wrong with its object: MISSING or the type of the exception.
        self._problems: Dict[Key, str] = {}

    def get(self, keys: Iterable[Key], now: float) -> Tuple[Dict[Key, Roads], Optional[str]]:
        """The roads of |keys| that there are, and what is wrong with the first object of |keys| that is not right."""
        keys = list(keys)
        for key in keys:
            at = self._at.get(key)
            if at is not None and 0 <= now - at < self._ttl_s:
                continue
            try:
                data = self._read(key)
                if data is None:
                    if key in self._roads:
                        log.warning("No incident roads for %d/%s any more", *key)
                    self._roads.pop(key, None)
                    self._digests.pop(key, None)
                    self._problems[key] = MISSING
                    continue
                digest = hashlib.sha256(data).hexdigest()
                if self._digests.get(key) != digest:
                    self._roads[key] = parse(data)
                    self._digests[key] = digest
                    log.info("Incident roads of %d/%s: %d roads", key[0], key[1], len(self._roads[key].fids))
                self._problems.pop(key, None)
            except (OSError, ValueError) as e:
                # The type only: the text of a store's error may have its answer in it.
                log.warning("Cannot read the incident roads of %d/%s: %s", key[0], key[1], type(e).__name__)
                self._problems[key] = type(e).__name__
            finally:
                self._at[key] = now
        wanted = set(keys)
        for key in [k for k in self._roads if k not in wanted]:
            del self._roads[key], self._digests[key]
        for key in [k for k in self._problems if k not in wanted]:
            del self._problems[key]
        problems = [self._problems[key] for key in sorted(keys) if key in self._problems]
        return {key: self._roads[key] for key in keys if key in self._roads}, (problems[0] if problems else None)
