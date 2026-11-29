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
from typing import Callable, Dict, Iterable, List, Optional, Tuple

from traffic_server import matcher

VERSION = 1
SUFFIX = ".incident_roads.json.gz"
PREFIX = "roads/"
CONTENT_TYPE = "application/gzip"
_CLASSES = ("motorway", "trunk")
SCALE = 10**5
# Far more than the four regions of Minnesota have (Minneapolis: about 1 MB inflated); a larger one is refused.
MAX_INFLATED = 64 << 20
MAX_SEGMENTS_IN_FEATURE = 1 << 15
# The cells of the search grid, in metres. A road is in every cell its segments come within REACH_M of.
CELL_M = 500.0
REACH_M = 40.0
_M_PER_DEG = 111320.0

log = logging.getLogger(__name__)

Key = Tuple[int, str]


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
    lat, lon in 1e-5 degrees), the bounding box of all points, and a grid of the roads near every cell.

    Distances are in metres in a local projection about the middle latitude of the region: x = lon * kx, y = lat * k.
    """

    __slots__ = ("fids", "oneway", "link", "refs", "points", "box", "kx", "grid")

    def __init__(self, rows: Iterable[Tuple[int, bool, bool, str, "array.array[int]"]]):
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
        lats = [p[i] for p in self.points for i in range(0, len(p), 2)]
        lons = [p[i] for p in self.points for i in range(1, len(p), 2)]
        # (min lat, min lon, max lat, max lon) in degrees; None without roads.
        self.box: Optional[Tuple[float, float, float, float]] = (
            (min(lats) / SCALE, min(lons) / SCALE, max(lats) / SCALE, max(lons) / SCALE) if lats else None
        )
        middle = (self.box[0] + self.box[2]) / 2 if self.box else 0.0
        self.kx = _M_PER_DEG * math.cos(math.radians(middle))
        grid: Dict[Tuple[int, int], List[int]] = {}
        for index, p in enumerate(self.points):
            cells = set()
            xy = [self.xy(p[i], p[i + 1]) for i in range(0, len(p), 2)]
            for (x0, y0), (x1, y1) in zip(xy, xy[1:]):
                for cx in range(int((min(x0, x1) - REACH_M) // CELL_M), int((max(x0, x1) + REACH_M) // CELL_M) + 1):
                    for cy in range(int((min(y0, y1) - REACH_M) // CELL_M), int((max(y0, y1) + REACH_M) // CELL_M) + 1):
                        cells.add((cx, cy))
            for cell in cells:
                grid.setdefault(cell, []).append(index)
        self.grid: Dict[Tuple[int, int], Tuple[int, ...]] = {cell: tuple(v) for cell, v in grid.items()}

    def xy(self, lat_e5: float, lon_e5: float) -> Tuple[float, float]:
        """Metres in the local projection of a point in 1e-5 degrees."""
        return lon_e5 / SCALE * self.kx, lat_e5 / SCALE * _M_PER_DEG

    def near(self, lat: float, lon: float) -> Tuple[int, ...]:
        """The indexes of the roads that may have a segment within REACH_M of the point."""
        x, y = self.xy(lat * SCALE, lon * SCALE)
        return self.grid.get((int(x // CELL_M), int(y // CELL_M)), ())

    def contains(self, lat: float, lon: float) -> bool:
        return self.box is not None and self.box[0] <= lat <= self.box[2] and self.box[1] <= lon <= self.box[3]


def _int(value: object, low: int, high: int) -> int:
    if type(value) is not int or not low <= value < high:
        raise ValueError("not a number in range")
    return value


def parse(data: bytes) -> Roads:
    """Reads what build() wrote; ValueError for anything else."""
    try:
        inflater = zlib.decompressobj(wbits=16 + zlib.MAX_WBITS)
        # Bounded, and without a buffer of the bound: GzipFile.read(n) allocates n bytes at once.
        text = inflater.decompress(data, MAX_INFLATED + 1)
        if len(text) > MAX_INFLATED:
            raise ValueError("too large")
        if not inflater.eof or inflater.unused_data:
            raise ValueError("not one whole gzip stream")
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
    except (zlib.error, ValueError, UnicodeDecodeError, RecursionError) as e:
        raise ValueError(f"Not incident roads: {type(e).__name__}: {e}"[:200]) from None
    return Roads(rows)


class Cache:
    """The parsed roads of every region, read with |read(key)| (None: there is no such object).

    The objects are read again every |ttl_s|: the bytes are compared by hash and parsed only when they changed. An
    object that cannot be read or parsed keeps the roads it had (none at first) and is tried again at the next call;
    one that is gone drops them.
    """

    def __init__(self, read: Callable[[Key], Optional[bytes]], ttl_s: float):
        self._read = read
        self._ttl_s = ttl_s
        self._roads: Dict[Key, Roads] = {}
        self._digests: Dict[Key, str] = {}
        # Key -> when it was last read whole.
        self._at: Dict[Key, float] = {}

    def get(self, keys: Iterable[Key], now: float) -> Dict[Key, Roads]:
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
                    # Missing is an answer: asked again after the interval, like a kept one.
                    self._at[key] = now
                    continue
                digest = hashlib.sha256(data).hexdigest()
                if self._digests.get(key) != digest:
                    self._roads[key] = parse(data)
                    self._digests[key] = digest
                    log.info("Incident roads of %d/%s: %d roads", key[0], key[1], len(self._roads[key].fids))
                self._at[key] = now
            except (OSError, ValueError) as e:
                # The type only: the text of a store's error may have its answer in it.
                log.warning("Cannot read the incident roads of %d/%s: %s", key[0], key[1], type(e).__name__)
                self._at.pop(key, None)
        wanted = set(keys)
        for key in [k for k in self._roads if k not in wanted]:
            del self._roads[key], self._digests[key]
        return {key: self._roads[key] for key in keys if key in self._roads}
