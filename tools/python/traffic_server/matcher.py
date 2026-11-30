"""Finds the road segments of a map file that the stations of a traffic feed report on.

The result depends on the map file and on the configuration of the feed, not on the traffic,
so it is computed once per map version and whenever the configuration changes.
"""

import json
import logging
import math
import re
from collections import defaultdict
from typing import Dict, Iterable, List, NamedTuple, Optional, Set, TextIO, Tuple

from traffic_server import mndot

M_PER_DEG = 111320.0

log = logging.getLogger(__name__)


class Road(NamedTuple):
    """A line of `traffic_tool --dump_roads`. Segment i goes from points[i] to points[i + 1]."""

    fid: int
    oneway: bool
    cls: str
    link: bool
    ref: str
    points: List[Tuple[float, float]]


# A station next to another on its corridor: (station id, metres along the line through the corridor's nodes).
Neighbour = Tuple[str, int]


class Station(NamedTuple):
    limit_mph: float
    # (feature id, first segment, number of segments, reverse direction)
    runs: List[Tuple[int, int, int, bool]]
    # The nearest stations with road segments (upstream, downstream) on the corridor, each None if there is none
    # before a break of the corridor. None as a whole: not known (a station without segments, or an older file).
    near: Optional[Tuple[Optional[Neighbour], Optional[Neighbour]]] = None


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
    # The line through the nodes cuts the curves of the road: half of the nodes are more than 275 m apart, some 2 km.
    # A road whose ref has the number of the corridor is the right road, so it may be this far from the line.
    # At 150 m other roads with the number come in, the far end of an interchange for one.
    max_dist_numbered_m: float = 80.0
    # (number of a corridor, other numbers its road has on the map). Only what was checked on the map:
    # I-394 west of I-494 is `US 12` alone there, with twelve stations.
    aliases: Tuple[Tuple[str, Tuple[str, ...]], ...] = (("394", ("12",)),)
    # The size of the cells of the search grid. It changes the speed, not the result.
    cell_m: float = 250.0


_ROUTE = re.compile(r"(?:I-|U\.S\.|T\.H\.|C\.S\.A\.H\.|C\.R\.)\s*(\d+[A-Z]?)(\s+\S.*)?")


# What a corridor is to the road of its number.
MAIN = "main"
# A road beside it, of the same number: 'I-35W CD', a collector/distributor road.
SIDE = "side"
# Its express lanes, a side road that the map tells apart: 'I-394 Rev', the reversible lanes.
EXPRESS = "express"


def parse_route(route: str) -> Tuple[Optional[str], str]:
    """The number of a route and what the corridor is to the road of that number.

    'I-35W' -> ('35W', MAIN), 'T.H.62' -> ('62', MAIN), 'Bassett Dr' -> (None, MAIN),
    'I-35W CD' -> ('35W', SIDE), 'T.H.77 CD 2' -> ('77', SIDE), 'I-394 Rev' -> ('394', EXPRESS).
    """
    m = _ROUTE.fullmatch(route.strip())
    if not m:
        return None, MAIN
    suffix = m.group(2)
    return m.group(1), MAIN if suffix is None else EXPRESS if suffix.split()[0] == "Rev" else SIDE


def route_number(route: str) -> Optional[str]:
    """'I-35W' -> '35W', 'T.H.62' -> '62', 'I-394 Rev' -> '394', 'Bassett Dr' -> None."""
    return parse_route(route)[0]


def ref_numbers(ref: str) -> Set[str]:
    """The route numbers in the ref of a road of the map: 'I 94;US:US/52' -> {'94', '52'}.

    The network is left out on purpose. MnDOT calls US 10 'T.H.10', and T.H.62 goes on as County Road 62
    (`CR 62;62`) for its last 200 m, with nodes on it. Other roads with the same number are not near the corridor.
    """
    return set(re.findall(r"\b\d+[A-Z]?\b", ref))


def is_express(ref: str) -> bool:
    """Whether the road is the express lanes of its route: 'I 394 EXPR;US:I:Express/394'."""
    return re.search(r"\bEXPR\b|:Express/", ref) is not None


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
    # MAIN, SIDE or EXPRESS.
    kind: str
    xy: List[Tuple[float, float]]
    # The distance from the first point to every point.
    dist: List[float]
    # (distance from the first point, station id) of the active stations.
    stations: List[Tuple[float, str]]


def _pieces(corridors: Iterable[mndot.Corridor], params: Params, to_xy) -> Tuple[List[_Piece], Dict[str, Station]]:
    pieces = []
    result = {}
    for c in corridors:
        number, kind = parse_route(c.route)
        piece = None
        for n in c.nodes:
            if n.station_id and n.active:
                # A station on an entrance or an exit measures the ramp; it is listed, without roads.
                # An id on several nodes is one station, with the limit of the first node.
                result.setdefault(n.station_id, Station(n.limit_mph, []))
            if n.node_type not in params.shape_node_types:
                continue
            xy = to_xy(n.lat, n.lon)
            gap = math.dist(piece.xy[-1], xy) if piece else 0.0
            if piece is None or gap > params.max_gap_m:
                piece = _Piece(number, kind, [], [], [])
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
    return pieces, result


def _fit(piece: _Piece, numbers: Set[str], express: bool, aliases: Dict[str, Tuple[str, ...]]) -> Optional[int]:
    """How well a road with these numbers in its ref suits the corridor: 0 is best, None is not at all."""
    if express:
        # Express lanes have the number of the main road but not its speed, nor that of another road beside it.
        return 0 if piece.kind == EXPRESS and piece.number in numbers else None
    if piece.kind != MAIN:
        # A road beside the main road has the number of the main road, on the map too.
        return 0 if piece.number in numbers else None
    if piece.number is None or piece.number in numbers:
        return 0
    # Its own number goes first: I-394 ends at I-94, which is `I 94;US 12` there.
    return 1 if numbers.intersection(aliases.get(piece.number, ())) else None


def _near(pieces: List[_Piece], matching: Dict[str, Station]) -> Dict[str, Tuple]:
    """Station.near of the stations of |matching| that have road segments.

    The nodes of a corridor are in the order of travel, so the station before is upstream. Stations without segments
    (outside the map, or on a road the map does not have) are passed over, and the distance goes on through them;
    a station on an entrance or an exit is not on the line at all. A piece ends where the corridor breaks, and so
    do the neighbours. An id on several nodes is one station, at its first node.
    """
    near = {}
    for piece in pieces:
        on_road = []
        for s, sid in piece.stations:
            if matching[sid].runs and sid not in near:
                near[sid] = None
                on_road.append((s, sid))
        for i, (s, sid) in enumerate(on_road):
            up = on_road[i - 1] if i else None
            down = on_road[i + 1] if i + 1 < len(on_road) else None
            near[sid] = (up and (up[1], round(s - up[0])), down and (down[1], round(down[0] - s)))
    return near


# The segments of one direction of a feature that a corridor was found for: segment -> (piece, distance along it).
_Found = Dict[int, Tuple[int, float]]


def _fill(found: _Found, middles: List[float], taken: Set[int], reverse: bool, max_len_m: float) -> _Found:
    """The segments between two segments of the same piece that were not found themselves.

    The line through the nodes is not the road: in a curve between distant nodes the road is too far from it,
    or turns too much. What lies between two segments of the feature on the same corridor is on it as well,
    as far along the corridor as it is along the road.
    """
    filled = {}
    segments = sorted(found)
    for a, b in zip(segments, segments[1:]):
        (pa, sa), (pb, sb) = found[a], found[b]
        length = middles[b] - middles[a]
        # The corridor has to go the way of the road, or the two ends are not one stretch of it.
        if b == a + 1 or pa != pb or length > max_len_m or (sa != sb and (sb < sa) != reverse):
            continue
        for idx in range(a + 1, b):
            if idx not in taken:
                filled[idx] = (pa, sa + (sb - sa) * (middles[idx] - middles[a]) / length)
    return filled


def _last(item) -> Tuple[int, float]:
    """(piece, distance along it) of the last segment a corridor was found for in a direction of a feature."""
    (_, reverse), found = item
    return found[min(found) if reverse else max(found)]


def _bridge(assigned, lengths, starts, ends, fits, params: Params) -> Dict[Tuple[int, bool, int], Tuple[int, float]]:
    """The segments between two stretches of one corridor that lie on different features, as _fill() within one.

    From the last segment a corridor was found for in a direction of a feature, the road is followed: to the end
    of the feature and on through the features that start there, as long as there is exactly one whose ref suits
    the corridor. If it comes to a segment of the same corridor farther along it, what was passed is on the
    corridor. The way along the road has to be about as long as the way along the corridor: the line through the
    nodes cuts curves, it does not leave a quarter out.
    """
    bridged = {}
    # Where two ways pass a segment, the first in this order has it, whatever the order of the roads.
    for (fid, reverse), found in sorted(assigned.items(), key=lambda item: (_last(item)[0], item[0])):
        idx = min(found) if reverse else max(found)
        pa, sa = found[idx]
        key = (fid, reverse)
        visited = {key}
        length = lengths[fid][idx] / 2
        path = []
        while True:
            idx += -1 if key[1] else 1
            if not 0 <= idx < len(lengths[key[0]]):
                following = [k for k in starts.get(ends[key], ()) if k[0] != key[0] and fits(k[0], pa)]
                if len(following) != 1 or following[0] in visited:
                    break
                key = following[0]
                visited.add(key)
                idx = len(lengths[key[0]]) - 1 if key[1] else 0
            seg = lengths[key[0]][idx]
            at = assigned.get(key, {}).get(idx)
            if at is not None:
                total = length + seg / 2
                along = at[1] - sa
                if path and at[0] == pa and along > 0 and abs(total - along) <= max(200.0, 0.25 * total):
                    for k, i, middle in path:
                        bridged.setdefault((*k, i), (pa, sa + along * middle / total))
                break
            path.append((key, idx, length + seg / 2))
            length += seg
            if length > params.max_gap_m:
                break
    return bridged


def match(corridors: List[mndot.Corridor], roads: List[Road], params: Params) -> Dict[str, Station]:
    """Returns the road segments of every active station of |corridors|, and for a station that has any its
    neighbours on the corridor (_near()).

    No segment of a direction of a feature goes to two stations.
    """
    lats = [n.lat for c in corridors for n in c.nodes]
    if not lats:
        return {}
    kx = M_PER_DEG * math.cos(math.radians(sum(lats) / len(lats)))

    def to_xy(lat: float, lon: float) -> Tuple[float, float]:
        return lon * kx, lat * M_PER_DEG

    pieces, result = _pieces(corridors, params, to_xy)
    aliases = dict(params.aliases)

    cell = params.cell_m
    reach = max(params.max_dist_m, params.max_dist_numbered_m)
    grid = defaultdict(list)
    for pi, piece in enumerate(pieces):
        for si in range(len(piece.xy) - 1):
            (x0, y0), (x1, y1) = piece.xy[si], piece.xy[si + 1]
            for cx in range(int((min(x0, x1) - reach) // cell), int((max(x0, x1) + reach) // cell) + 1):
                for cy in range(int((min(y0, y1) - reach) // cell), int((max(y0, y1) + reach) // cell) + 1):
                    grid[(cx, cy)].append((pi, si))

    min_cos = math.cos(math.radians(params.max_angle_deg))
    matched = defaultdict(list)
    # By direction of a feature (feature id, reverse): segment -> (piece, distance along it).
    assigned = {}
    # What _bridge() needs of the roads: the lengths of the segments and the refs by feature, the directions of
    # features that start at a point, and the point a direction of a feature ends at.
    lengths, refs, starts, ends = {}, {}, defaultdict(list), {}
    seen = set()
    for road in roads:
        if road.link or len(road.points) < 2 or road.fid in seen:
            continue
        seen.add(road.fid)
        numbers = ref_numbers(road.ref)
        express = is_express(road.ref)
        fits = {}
        xy = [to_xy(lat, lon) for lat, lon in road.points]
        # The distance along the road to the middle of every segment.
        middles = []
        travelled = 0.0
        # By direction of the segment (forward, reverse) and by corridor of the main road or of a road beside it.
        found = {(reverse, side): {} for reverse in (False, True) for side in (False, True)}
        for idx in range(len(xy) - 1):
            (ax, ay), (bx, by) = xy[idx], xy[idx + 1]
            length = math.hypot(bx - ax, by - ay)
            middles.append(travelled + length / 2)
            travelled += length
            if length == 0.0:
                continue
            mx, my = (ax + bx) / 2, (ay + by) / 2
            best = {}
            for pi, si in grid.get((int(mx // cell), int(my // cell)), ()):
                piece = pieces[pi]
                if pi not in fits:
                    fits[pi] = _fit(piece, numbers, express, aliases)
                fit = fits[pi]
                if fit is None:
                    continue
                (x0, y0), (x1, y1) = piece.xy[si], piece.xy[si + 1]
                dx, dy = x1 - x0, y1 - y0
                plen = math.hypot(dx, dy)
                t = max(0.0, min(1.0, ((mx - x0) * dx + (my - y0) * dy) / (plen * plen)))
                d = math.hypot(mx - (x0 + t * dx), my - (y0 + t * dy))
                if d > (params.max_dist_m if piece.number is None else params.max_dist_numbered_m):
                    continue
                cos = ((bx - ax) * dx + (by - ay) * dy) / (length * plen)
                if abs(cos) < min_cos:
                    continue
                reverse = cos < 0
                if reverse and road.oneway:
                    continue
                # The best fit, then the nearest. The rest only makes the choice independent of the order.
                rank = (fit, d, pi, si)
                key = (reverse, piece.kind != MAIN)
                if key not in best or rank < best[key][0]:
                    best[key] = (rank, piece.dist[si] + t * plen)
            for key, (rank, s) in best.items():
                found[key][idx] = (rank[2], s)

        for reverse in (False, True):
            # The main road first, with its holes: what a side road corridor may take is what is left.
            taken = {}
            for side in (False, True):
                direct = {idx: at for idx, at in found[(reverse, side)].items() if idx not in taken}
                taken.update(direct)
                taken.update(_fill(direct, middles, set(taken), reverse, params.max_gap_m))
            if taken:
                assigned[(road.fid, reverse)] = taken
        lengths[road.fid] = [math.dist(xy[i], xy[i + 1]) for i in range(len(xy) - 1)]
        refs[road.fid] = (numbers, express)
        starts[road.points[0]].append((road.fid, False))
        if not road.oneway:
            starts[road.points[-1]].append((road.fid, True))
        ends[(road.fid, False)] = road.points[-1]
        ends[(road.fid, True)] = road.points[0]

    def fits(fid: int, pi: int) -> bool:
        return _fit(pieces[pi], *refs[fid], aliases) is not None

    at_segment = _bridge(assigned, lengths, starts, ends, fits, params)
    for (fid, reverse), part in assigned.items():
        for idx, at in part.items():
            at_segment[(fid, reverse, idx)] = at
    for segment, (pi, s) in at_segment.items():
        near = min(pieces[pi].stations, key=lambda st: abs(st[0] - s), default=None)
        if near is not None and abs(near[0] - s) <= params.max_reach_m:
            matched[near[1]].append(segment)

    for station_id, segments in matched.items():
        runs = result[station_id].runs
        for fid, reverse, idx in sorted(set(segments)):
            if runs and runs[-1][0] == fid and runs[-1][3] == reverse and runs[-1][1] + runs[-1][2] == idx:
                runs[-1] = (fid, runs[-1][1], runs[-1][2] + 1, reverse)
            else:
                runs.append((fid, idx, 1, reverse))
    for station_id, near in _near(pieces, result).items():
        result[station_id] = result[station_id]._replace(near=near)
    return result


_REPORT_MAX_IDS = 5


def report(corridors: Iterable[mndot.Corridor], matching: Dict[str, Station]) -> str:
    """What to compare after a new map or a new configuration: the totals, and the stations without roads by corridor.

    Corridors whose stations all have roads are left out. Stations outside the map are counted: they stay the same.
    """
    with_roads = sum(1 for st in matching.values() if st.runs)
    segments = sum(count for st in matching.values() for _, _, count, _ in st.runs)
    lines = [f"{len(matching)} stations, {with_roads} with road segments, {segments} road segments"]

    nodes_of = defaultdict(int)
    stations = defaultdict(list)
    for c in corridors:
        for n in c.nodes:
            if n.station_id in matching:
                nodes_of[n.station_id] += 1
                if n.station_id not in stations[(c.route, c.direction)]:
                    stations[(c.route, c.direction)].append(n.station_id)
    repeated = sorted(sid for sid, count in nodes_of.items() if count > 1)
    if repeated:
        lines.append(f"Station ids on more than one node: {', '.join(repeated)}")

    without = []
    for (route, direction), ids in stations.items():
        empty = [sid for sid in ids if not matching[sid].runs]
        if empty:
            # A few are named, to be looked up; a long list is a stretch outside the map.
            names = f" ({', '.join(empty)})" if len(empty) <= _REPORT_MAX_IDS else ""
            without.append(f"  {route} {direction}: {len(empty)} of {len(ids)}{names}")
    if without:
        lines.append("Stations without road segments:")
        lines.extend(without)
    return "\n".join(lines)


def _station_json(st: Station) -> dict:
    """"near" only where it is known: a matching without it is written as it was before there was one."""
    out = {"limit_mph": st.limit_mph, "runs": st.runs}
    if st.near is not None:
        out["near"] = st.near
    return out


def _neighbour_from_json(raw: object) -> Optional[Neighbour]:
    """[station id, metres] as to_json() writes it, or ValueError: not a name, or not a distance."""
    if not isinstance(raw, list) or len(raw) != 2:
        raise ValueError("not a station and its distance")
    station_id, metres = raw
    if not isinstance(station_id, str) or not station_id:
        raise ValueError("not a station id")
    if isinstance(metres, bool) or not isinstance(metres, (int, float)) or not math.isfinite(metres) or metres < 0:
        raise ValueError("not a distance")
    return station_id, round(metres)


def _near_from_json(raw: object) -> Optional[Tuple[Optional[Neighbour], Optional[Neighbour]]]:
    """Station.near of a list of two entries, each null or a neighbour; ValueError for anything else."""
    if not isinstance(raw, list) or len(raw) != 2:
        raise ValueError("not two neighbours")
    up, down = (None if n is None else _neighbour_from_json(n) for n in raw)
    return up, down


def to_json(matching: Dict[str, Station]) -> str:
    return json.dumps(
        {"stations": {sid: _station_json(st) for sid, st in sorted(matching.items())}},
        separators=(",", ":"),
    )


def from_json(text: str) -> Dict[str, Station]:
    """Reads what to_json() wrote, also a file of before "near": its stations have none, and none is estimated.

    The roads of a station are needed to publish what is measured, its neighbours are not: a "near" that is not
    what to_json() writes is read as none, with one warning for the file, and the rest of the file is used.
    Anything else that is not as written raises, ValueError, KeyError, TypeError, AttributeError or OverflowError.
    """
    matching = {}
    unreadable = []
    for sid, st in json.loads(text)["stations"].items():
        near = None
        if st.get("near") is not None:
            try:
                near = _near_from_json(st["near"])
            except ValueError:
                unreadable.append(sid)
        runs = [(int(f), int(a), int(n), bool(r)) for f, a, n, r in st["runs"]]
        matching[sid] = Station(float(st["limit_mph"]), runs, near)
    if unreadable:
        log.warning('The "near" of %d stations is not one and is read as none: %s', len(unreadable),
                    ", ".join(unreadable[:_REPORT_MAX_IDS]))
    return matching
