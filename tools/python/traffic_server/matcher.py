"""Finds the road segments of a map file that the stations of a traffic feed report on.

The result depends on the map file and on the configuration of the feed, not on the traffic,
so it is computed once per map version and whenever the configuration changes.
"""

import json
import math
import re
from collections import defaultdict
from typing import Dict, Iterable, List, NamedTuple, Optional, Set, TextIO, Tuple

from traffic_server import mndot

_M_PER_DEG = 111320.0


class Road(NamedTuple):
    """A line of `traffic_tool --dump_roads`. Segment i goes from points[i] to points[i + 1]."""

    fid: int
    oneway: bool
    cls: str
    link: bool
    ref: str
    points: List[Tuple[float, float]]


class Station(NamedTuple):
    limit_mph: float
    # (feature id, first segment, number of segments, reverse direction)
    runs: List[Tuple[int, int, int, bool]]


class Params(NamedTuple):
    # A road segment belongs to a corridor if its middle is this close to the line through the nodes ...
    max_dist_m: float = 40.0
    # ... and it runs in the direction of the corridor. The other carriageway is as close but opposite.
    max_angle_deg: float = 30.0
    # Nodes farther apart than this are not connected: the corridor is not known in between.
    max_gap_m: float = 5000.0
    # How far along the corridor the speed at a station is taken to hold.
    max_reach_m: float = 3000.0
    # The nodes that lie on the road itself. Entrances and exits are placed on the ramps.
    shape_node_types: Tuple[str, ...] = ("Station", "Intersection")


def route_number(route: str) -> Optional[str]:
    """'I-35W' -> '35W', 'T.H.62' -> '62', 'Bassett Dr' -> None."""
    m = re.fullmatch(r"(?:I-|U\.S\.|T\.H\.|C\.S\.A\.H\.|C\.R\.)\s*(\d+[A-Z]?)", route.strip())
    return m.group(1) if m else None


def ref_numbers(ref: str) -> Set[str]:
    """The route numbers in the ref of a road of the map: 'I 94;US:US/52' -> {'94', '52'}."""
    return set(re.findall(r"\b\d+[A-Z]?\b", ref))


def load_roads(f: TextIO) -> List[Road]:
    roads = []
    for line in f:
        fid, oneway, cls, link, ref, points = line.rstrip("\n").split("\t")
        roads.append(
            Road(
                int(fid),
                oneway == "1",
                cls,
                link == "1",
                ref,
                [(float(lat), float(lon)) for lat, lon in (p.split(",") for p in points.split(";"))],
            )
        )
    return roads


class _Piece(NamedTuple):
    """A stretch of a corridor without gaps, in metres."""

    number: Optional[str]
    xy: List[Tuple[float, float]]
    # The distance from the first point to every point.
    dist: List[float]
    # (distance from the first point, station id) of the active stations.
    stations: List[Tuple[float, str]]


def _pieces(corridors: Iterable[mndot.Corridor], params: Params, to_xy) -> Tuple[List[_Piece], Dict[str, Station]]:
    pieces = []
    result = {}
    for c in corridors:
        number = route_number(c.route)
        piece = None
        for n in c.nodes:
            if n.node_type not in params.shape_node_types:
                continue
            xy = to_xy(n.lat, n.lon)
            gap = math.dist(piece.xy[-1], xy) if piece else 0.0
            if piece is None or gap > params.max_gap_m:
                piece = _Piece(number, [], [], [])
                pieces.append(piece)
                gap = 0.0
            if piece.xy and gap == 0.0:
                # A second node at the same place adds no shape, but it may be a station.
                pass
            else:
                piece.xy.append(xy)
                piece.dist.append((piece.dist[-1] if piece.dist else 0.0) + gap)
            if n.station_id and n.active:
                piece.stations.append((piece.dist[-1], n.station_id))
                result[n.station_id] = Station(n.limit_mph, [])
    return pieces, result


def match(corridors: List[mndot.Corridor], roads: List[Road], params: Params) -> Dict[str, Station]:
    """Returns the road segments of every active station of |corridors|."""
    lats = [n.lat for c in corridors for n in c.nodes]
    if not lats:
        return {}
    kx = _M_PER_DEG * math.cos(math.radians(sum(lats) / len(lats)))

    def to_xy(lat: float, lon: float) -> Tuple[float, float]:
        return lon * kx, lat * _M_PER_DEG

    pieces, result = _pieces(corridors, params, to_xy)

    cell = 250.0
    grid = defaultdict(list)
    for pi, piece in enumerate(pieces):
        for si in range(len(piece.xy) - 1):
            (x0, y0), (x1, y1) = piece.xy[si], piece.xy[si + 1]
            for cx in range(int((min(x0, x1) - params.max_dist_m) // cell), int((max(x0, x1) + params.max_dist_m) // cell) + 1):
                for cy in range(int((min(y0, y1) - params.max_dist_m) // cell), int((max(y0, y1) + params.max_dist_m) // cell) + 1):
                    grid[(cx, cy)].append((pi, si))

    min_cos = math.cos(math.radians(params.max_angle_deg))
    matched = defaultdict(list)
    for road in roads:
        if road.link or len(road.points) < 2:
            continue
        numbers = ref_numbers(road.ref)
        xy = [to_xy(lat, lon) for lat, lon in road.points]
        for idx in range(len(xy) - 1):
            (ax, ay), (bx, by) = xy[idx], xy[idx + 1]
            length = math.hypot(bx - ax, by - ay)
            if length == 0.0:
                continue
            mx, my = (ax + bx) / 2, (ay + by) / 2
            # The best corridor for the forward and for the reverse direction of the segment.
            best = {False: None, True: None}
            for pi, si in grid.get((int(mx // cell), int(my // cell)), ()):
                piece = pieces[pi]
                if piece.number is not None and piece.number not in numbers:
                    continue
                (x0, y0), (x1, y1) = piece.xy[si], piece.xy[si + 1]
                dx, dy = x1 - x0, y1 - y0
                plen = math.hypot(dx, dy)
                t = max(0.0, min(1.0, ((mx - x0) * dx + (my - y0) * dy) / (plen * plen)))
                d = math.hypot(mx - (x0 + t * dx), my - (y0 + t * dy))
                if d > params.max_dist_m:
                    continue
                cos = ((bx - ax) * dx + (by - ay) * dy) / (length * plen)
                if abs(cos) < min_cos:
                    continue
                reverse = cos < 0
                if reverse and road.oneway:
                    continue
                if best[reverse] is None or d < best[reverse][0]:
                    best[reverse] = (d, pi, piece.dist[si] + t * plen)
            for reverse, found in best.items():
                if found is None:
                    continue
                _, pi, s = found
                near = min(pieces[pi].stations, key=lambda st: abs(st[0] - s), default=None)
                if near is not None and abs(near[0] - s) <= params.max_reach_m:
                    matched[near[1]].append((road.fid, reverse, idx))

    for station_id, segments in matched.items():
        runs = result[station_id].runs
        for fid, reverse, idx in sorted(set(segments)):
            if runs and runs[-1][0] == fid and runs[-1][3] == reverse and runs[-1][1] + runs[-1][2] == idx:
                runs[-1] = (fid, runs[-1][1], runs[-1][2] + 1, reverse)
            else:
                runs.append((fid, idx, 1, reverse))
    return result


def to_json(matching: Dict[str, Station]) -> str:
    return json.dumps(
        {"stations": {sid: {"limit_mph": st.limit_mph, "runs": st.runs} for sid, st in sorted(matching.items())}},
        separators=(",", ":"),
    )


def from_json(text: str) -> Dict[str, Station]:
    return {
        sid: Station(float(st["limit_mph"]), [(int(f), int(a), int(n), bool(r)) for f, a, n, r in st["runs"]])
        for sid, st in json.loads(text)["stations"].items()
    }
