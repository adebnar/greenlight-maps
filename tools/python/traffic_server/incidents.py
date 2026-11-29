"""Places the incidents of the feed on the roads of a map file, and tells which close their road.

The rules are those of docs/superpowers/specs/2026-11-29-traffic-project-2b-incidents.md ("On the server"):

- An incident is placed on the nearest segment of a motorway or trunk road (links included) within MAX_DIST_M whose
  direction of travel is within MAX_ANGLE_DEG of the incident's dir. The feed's dir is the nominal direction of the
  route (US 10 "WB" runs north-north-west in places), not a compass heading, hence the wide angle. A one-way road is
  travelled along its points (direction 0), a two-way road in both directions.
- The roads whose ref has the number of the incident's route (matcher.route_number() of its road, as the stations are
  matched: 'I-94' to 'I 94;US 52', 'T.H.100' to 'MN 100') come first: if one of them is a candidate, only they are.
- Two roads that are both within TIE_M of the nearest distance are a tie, and the incident is not placed: a frontage
  road, a ramp beside the main road. The next feature of the same road is no tie: a road whose nearest point is an
  end of it that lies on the nearest road (within SAME_PLACE_M) continues it.
- Only an incident of the main line (lane_code Mainline, and not of a corridor beside it: 'I-94 CD', 'I-394 Rev')
  placed on a road of its route that is not a link is published on its segment, with its lanes. Every other one is a
  point: no segment, no lanes, never closing, and a lane code other than Mainline is named in its detail ("Exit
  ramp: Debris"). Its placement still chooses its region.
- An incident on its segment closes it if it is within MAX_CLOSING_ANGLE_DEG of its dir and blocks every travel lane,
  unless a second road of its route that is not a link and runs the same way is within MAX_DIST_M too (a collector or
  express carriageway beside the main line: which one is closed is not certain enough). The pieces of one road split
  end to end are not a second road (_parallel).
- Every incident is in one region at most: the one whose roads place it (the nearest, then the region name that sorts
  first), else, as a point, the one with the nearest motorway or trunk road within MAX_POINT_DIST_M.
"""

import logging
import math
from typing import Callable, Dict, Iterable, List, NamedTuple, Optional, Tuple

from traffic_server import incident_roads, matcher, mndot
from traffic_server import incidents_format as inf
from traffic_server.incident_roads import Key, Roads

MAX_DIST_M = 40.0
MAX_ANGLE_DEG = 80.0
MAX_CLOSING_ANGLE_DEG = 60.0
MAX_POINT_DIST_M = 2000.0
TIE_M = 5.0
SAME_PLACE_M = 1.0
# The feed is written every 30 s; one older than this is of a feed that stopped. One further ahead of our clock is a
# mistake (publisher.MAX_AHEAD_S).
MAX_FEED_AGE_S = 900
MAX_FEED_AHEAD_S = 120
# A read of the feed that fails is made up for by the last one that did not, while that is this old at most: one
# missed read neither removes the incidents for a cycle nor opens a closed road. publisher.HeldFeed.
HOLD_S = 300
HEADINGS = {"NB": 0.0, "EB": 90.0, "SB": 180.0, "WB": 270.0}
MAINLINE = "Mainline"
# The words of a lane code are cut to this, so that the detail after them stays.
MAX_LANE_WORDS_BYTES = 24
# The lane codes of IRIS (us.mn.state.dot.tms.LaneCode, as incident.xml writes them) that an incident may have, in
# words. Others are shown as they are.
LANE_WORDS = {
    "Auxiliary": "Auxiliary lane",
    "Bypass": "Ramp meter bypass",
    "CD Lane": "Collector road",
    "Exit": "Exit ramp",
    "HOT": "Express lane",
    "HOV": "HOV lane",
    "Merge": "Entrance ramp",
    "Omnibus": "Bus lane",
    "Parking": "Parking lane",
    "Passage": "Entrance ramp",
    "Queue": "Entrance ramp",
    "Reversible": "Reversible lane",
    "Shoulder": "Shoulder",
    "Wrong Way": "Exit ramp",
}
# More than MnDOT has ever had at once by far; the most recently reported are placed, the rest dropped.
MAX_FEED = 5000

log = logging.getLogger(__name__)

# (feature id, segment index, direction 0/1)
Segment = Tuple[int, int, int]
_M_PER_DEG = 111320.0


class Placement(NamedTuple):
    # Metres from the incident to the segment.
    dist: float
    segment: Segment
    # Degrees between the direction of travel and the incident's dir.
    angle: float
    link: bool
    # The road has the number of the incident's route.
    route: bool
    # Another road of the route that is not a link runs the same way within MAX_DIST_M.
    parallel: bool = False


class StaleFeed(ValueError):
    pass


def check_feed_time(feed_time: int, now: float) -> None:
    """StaleFeed for a feed more than MAX_FEED_AGE_S old or more than MAX_FEED_AHEAD_S ahead of |now|."""
    if now - feed_time > MAX_FEED_AGE_S:
        raise StaleFeed(f"The incidents are {int(now - feed_time)} s old")
    if feed_time - now > MAX_FEED_AHEAD_S:
        raise StaleFeed(f"The incidents are {int(feed_time - now)} s ahead of the clock")


def _angle(a: float, b: float) -> float:
    d = abs(a - b) % 360.0
    return min(d, 360.0 - d)


Projection = Callable[[float, float], Tuple[float, float]]


def _projection(lat: float) -> Projection:
    """Metres of points in 1e-5 degrees, in a projection about |lat|: the same for every region."""
    kx = _M_PER_DEG * math.cos(math.radians(lat)) / incident_roads.SCALE
    ky = _M_PER_DEG / incident_roads.SCALE

    def xy(lat_e5: float, lon_e5: float) -> Tuple[float, float]:
        return lon_e5 * kx, lat_e5 * ky

    return xy


class _Candidate(NamedTuple):
    dist: float
    road: int
    segment: int
    direction: int
    angle: float
    px: float
    py: float
    at_end: bool
    route: bool


def _xy(roads: Roads, road: int, proj: Projection) -> List[Tuple[float, float]]:
    p = roads.points[road]
    return [proj(p[i], p[i + 1]) for i in range(0, len(p), 2)]


def _project(x: float, y: float, x0: float, y0: float, x1: float, y1: float) -> Tuple[float, float, float, float]:
    """(distance, t in [0, 1], x and y of the nearest point) of the point to the segment."""
    dx, dy = x1 - x0, y1 - y0
    length2 = dx * dx + dy * dy
    t = 0.0 if length2 == 0 else max(0.0, min(1.0, ((x - x0) * dx + (y - y0) * dy) / length2))
    px, py = x0 + t * dx, y0 + t * dy
    return math.hypot(x - px, y - py), t, px, py


def _here(inc: mndot.Incident) -> Tuple[Projection, float, float]:
    proj = _projection(inc.lat)
    x, y = proj(inc.lat * incident_roads.SCALE, inc.lon * incident_roads.SCALE)
    return proj, x, y


_ALIASES = dict(matcher.Params().aliases)


def _numbers(route: str) -> frozenset:
    """The numbers a road of |route| may have in its ref: its own, and those of matcher.Params.aliases."""
    number = matcher.route_number(route)
    return frozenset() if number is None else frozenset((number,) + _ALIASES.get(number, ()))


def _candidates(inc: mndot.Incident, roads: Roads) -> Tuple[List[_Candidate], Projection]:
    """Per road the nearest segment within MAX_DIST_M with a direction that agrees, nearest first."""
    proj, x, y = _here(inc)
    numbers = _numbers(inc.road)
    heading = HEADINGS.get(inc.heading)
    if heading is None:
        return [], proj
    found = []
    for road in roads.near(inc.lat, inc.lon):
        xy = _xy(roads, road, proj)
        best: Optional[_Candidate] = None
        for i, ((x0, y0), (x1, y1)) in enumerate(zip(xy, xy[1:])):
            if x0 == x1 and y0 == y1:
                continue
            dist, t, px, py = _project(x, y, x0, y0, x1, y1)
            if dist > MAX_DIST_M or (best is not None and dist >= best.dist):
                continue
            bearing = math.degrees(math.atan2(x1 - x0, y1 - y0))
            forward, backward = _angle(bearing, heading), _angle(bearing + 180.0, heading)
            if forward <= MAX_ANGLE_DEG:
                direction, angle = 0, forward
            elif not roads.oneway[road] and backward <= MAX_ANGLE_DEG:
                direction, angle = 1, backward
            else:
                continue
            at_end = (i == 0 and t == 0.0) or (i == len(xy) - 2 and t == 1.0)
            best = _Candidate(dist, road, i, direction, angle, px, py, at_end,
                              bool(numbers & matcher.ref_numbers(roads.refs[road])))
        if best is not None:
            found.append(best)
    found.sort(key=lambda c: (c.dist, roads.fids[c.road], c.segment))
    return found, proj


def _on(roads: Roads, road: int, px: float, py: float, proj: Projection) -> bool:
    xy = _xy(roads, road, proj)
    return any(_project(px, py, *a, *b)[0] <= SAME_PLACE_M for a, b in zip(xy, xy[1:]))


def _parallel(best: _Candidate, found: List[_Candidate], roads: Roads, proj: Projection) -> bool:
    """Whether a road of the route that is not a link, other than |best| and the features that continue it, runs the
    same way within MAX_DIST_M (all of |found| do).

    A feature continues |best| if a chain of features within reach joins them, each with an end on the one before
    or the one before with an end on it, and each nearest to the incident at an end of it (or |best| is, for the
    first): the pieces of a road split at a bridge. A road beside the incident is nearest at a point within it, even
    if it ends on the main line further on (a collector road that merges): that one counts.
    """
    others = [c for c in found if c.road != best.road and c.route]

    def ends(road: int) -> List[Tuple[float, float]]:
        xy = _xy(roads, road, proj)
        return [xy[0], xy[-1]]

    def joined(a: int, b: int) -> bool:
        return (any(_on(roads, b, *p, proj) for p in ends(a))
                or any(_on(roads, a, *p, proj) for p in ends(b)))

    chain = [best]
    while True:
        more = [c for c in others if c not in chain
                and any((c.at_end or (link is best and best.at_end)) and joined(link.road, c.road) for link in chain)]
        if not more:
            break
        chain += more
    return any(not roads.link[c.road] for c in others if c not in chain)


def locate(inc: mndot.Incident, roads: Roads) -> Optional[Placement]:
    """Where on |roads| the incident is, or None. See the rules above."""
    found, proj = _candidates(inc, roads)
    if any(c.route for c in found):
        found = [c for c in found if c.route]
    if not found:
        return None
    best = found[0]
    for other in found[1:]:
        if other.dist - best.dist > TIE_M:
            break
        if other.at_end and _on(roads, best.road, other.px, other.py, proj):
            # The same road, in the next feature.
            continue
        if best.at_end and _on(roads, other.road, best.px, best.py, proj):
            continue
        return None
    parallel = best.route and _parallel(best, found, roads, proj)
    return Placement(best.dist, (roads.fids[best.road], best.segment, best.direction), best.angle,
                     roads.link[best.road], best.route, parallel)


def place(inc: mndot.Incident, roads: Roads) -> Optional[Segment]:
    """The segment of |roads| the incident is on, or None."""
    placement = locate(inc, roads)
    return None if placement is None else placement.segment


def on_main_line(inc: mndot.Incident, placement: Optional[Placement]) -> bool:
    """Whether the incident is published on the segment of |placement|: the main line of a road of its route. Not one
    of a corridor beside it with its number ('I-94 CD', 'I-394 Rev'): the map may not have it as a road of its own."""
    return (placement is not None and placement.route and not placement.link and inc.lane_code == MAINLINE
            and matcher.parse_route(inc.road)[1] == matcher.MAIN)


def closes(inc: mndot.Incident, placement: Optional[Placement]) -> bool:
    return (on_main_line(inc, placement) and not placement.parallel and placement.angle <= MAX_CLOSING_ANGLE_DEG
            and len(inc.lanes) > 0 and all(v == 2 for v in inc.lanes))


def detail(inc: mndot.Incident) -> str:
    """The detail of the feed, after the lane code in words if that is not the main line."""
    lane = "" if inc.lane_code == MAINLINE else inf.clean(LANE_WORDS.get(inc.lane_code, inc.lane_code))
    lane = lane.encode("utf-8")[:MAX_LANE_WORDS_BYTES].decode("utf-8", "ignore").rstrip()
    if not lane:
        return inc.detail
    return f"{lane}: {inc.detail}" if inf.clean(inc.detail) else lane


def nearest_road_m(inc: mndot.Incident, roads: Roads, limit_m: float = MAX_POINT_DIST_M) -> Optional[float]:
    """The distance to the nearest motorway or trunk road of |roads|, whatever its direction; None beyond |limit_m|."""
    proj, x, y = _here(inc)
    rx, ry = roads.xy(inc.lat * incident_roads.SCALE, inc.lon * incident_roads.SCALE)
    cx, cy = int(rx // incident_roads.CELL_M), int(ry // incident_roads.CELL_M)
    reach = int(limit_m // incident_roads.CELL_M) + 1
    near = set()
    for dx in range(-reach, reach + 1):
        for dy in range(-reach, reach + 1):
            near.update(roads.grid.get((cx + dx, cy + dy), ()))
    best: Optional[float] = None
    for road in near:
        xy = _xy(roads, road, proj)
        for a, b in zip(xy, xy[1:]):
            d = _project(x, y, *a, *b)[0]
            if d <= limit_m and (best is None or d < best):
                best = d
    return best


def _entry(inc: mndot.Incident, placement: Optional[Placement]) -> inf.Entry:
    if not on_main_line(inc, placement):
        return inf.Entry(inc.kind, inc.lat, inc.lon, None, False, inc.reported, (), detail(inc), inc.road,
                         inc.heading, inc.location)
    return inf.Entry(inc.kind, inc.lat, inc.lon, placement.segment, closes(inc, placement), inc.reported,
                     tuple(inc.lanes), inc.detail, inc.road, inc.heading, inc.location)


def entries(feed: List[mndot.Incident], roads: Dict[str, Roads]) -> Dict[str, List[inf.Entry]]:
    """The incidents of the regions of one map version, by region name, each sorted by incident name.

    An incident is in one region at most: the one whose roads place it (the smallest distance, then the name that
    sorts first), else, as a point, the one whose nearest motorway or trunk road is nearest (the same tie rule), if
    that is within MAX_POINT_DIST_M; else in none.
    """
    result: Dict[str, List[inf.Entry]] = {name: [] for name in roads}
    for inc in sorted(feed, key=lambda i: i.name):
        placed = []
        for name, rs in roads.items():
            placement = locate(inc, rs)
            if placement is not None:
                # A road of the route first. To the centimetre: what is equally far by the numbers of the file is a
                # tie, decided by the name.
                placed.append((not placement.route, round(placement.dist, 2), name, placement))
        if placed:
            *_, name, placement = min(placed, key=lambda p: p[:3])
            result[name].append(_entry(inc, placement))
            continue
        near = [(round(d, 2), name) for name, rs in roads.items() for d in (nearest_road_m(inc, rs),) if d is not None]
        if near:
            result[min(near)[1]].append(_entry(inc, None))
    return result


def for_regions(feed: List[mndot.Incident], roads: Dict[Key, Roads], keys: Iterable[Key]) -> Dict[Key, List[inf.Entry]]:
    """entries() for every (map version, region) of |keys|, each map version apart. A region without roads has no
    incidents. Of more than inf.MAX_ENTRIES, the most recently reported are kept."""
    keys = list(keys)
    if len(feed) > MAX_FEED:
        log.warning("%d incidents in the feed, the %d most recent are placed", len(feed), MAX_FEED)
        feed = sorted(feed, key=lambda i: -i.reported)[:MAX_FEED]
    result: Dict[Key, List[inf.Entry]] = {key: [] for key in keys}
    for version in sorted({v for v, _ in keys}):
        by_name = entries(feed, {r: roads[(v, r)] for v, r in keys if v == version and (v, r) in roads})
        for region, found in by_name.items():
            key = (version, region)
            if len(found) > inf.MAX_ENTRIES:
                log.warning("%d/%s: %d incidents, the %d most recent are published", version, region, len(found),
                            inf.MAX_ENTRIES)
                # Stable: by name among those reported at the same time.
                recent = set(map(id, sorted(found, key=lambda e: -e.reported)[: inf.MAX_ENTRIES]))
                found = [e for e in found if id(e) in recent]
            result[key] = found
    return result
