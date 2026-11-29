"""Places the incidents of the feed on the roads of a map file, tells which close their road, and makes the incidents
files of a publishing cycle (publish()).

The rule, in the order it is applied (docs/TRAFFIC_SERVER.md, "Incidents"):

1. Candidates (_candidates): per motorway or trunk road of the map file, links included, its nearest segment within
   MAX_DIST_M of the incident whose direction of travel is within MAX_ANGLE_DEG of the incident's dir. The feed's dir
   is the nominal direction of the route (US 10 "WB" runs north-north-west in places), not a compass heading, hence
   the wide angle. A one-way road is travelled along its points (direction 0), a two-way road in both directions.
2. Route: if any candidate's ref has the number of the incident's road (matcher.route_number() and the aliases of
   matcher.Params, as the stations are matched: 'I-94' to 'I 94;US 52', 'T.H.100' to 'MN 100'), only those count.
3. Nearest (locate): the nearest candidate is the placement, unless another is within TIE_M of its distance and is
   not the same road (_same_road): a frontage road or a ramp beside the main road is a tie, and the incident is not
   placed.
4. Main line (on_main_line): only an incident of the main line (lane_code Mainline, and not of a corridor beside it:
   'I-94 CD', 'I-394 Rev') placed on a road of its route that is not a link is published on its segment, with its
   lanes. Every other one is a point: no segment, no lanes, never closing, and a lane code other than Mainline is
   named in its detail ("Exit ramp: Debris"). Its placement still chooses its region.
5. Closure (closes): an incident on the main line closes its segment if it blocks every travel lane, the road runs
   within MAX_CLOSING_ANGLE_DEG of its dir, and no other road of its route that is not a link runs the same way within
   MAX_DIST_M (_parallel: a collector or express carriageway beside the main line, where which one is closed is not
   certain enough). The pieces of one road split end to end are one road (_pieces).
6. Region (entries): every incident is in one region of a map version at most: the one whose roads place it (a road
   of the route first, then the nearest, then the region name that sorts first), else, as a point, the one with the
   nearest motorway or trunk road within MAX_POINT_DIST_M.
"""

import logging
import math
from typing import Callable, Dict, Iterable, List, NamedTuple, Optional, Set, Tuple

from traffic_server import incident_roads, matcher, mndot, runs
from traffic_server import incidents_format as inf
from traffic_server.incident_roads import Key, Roads

MAX_DIST_M = 40.0
MAX_ANGLE_DEG = 80.0
MAX_CLOSING_ANGLE_DEG = 60.0
MAX_POINT_DIST_M = 2000.0
TIE_M = 5.0
SAME_PLACE_M = 1.0
# The feed is written every 30 s; one older than this is of a feed that stopped. One further ahead of our clock than
# runs.MAX_AHEAD_S is a mistake, as with the speeds.
MAX_FEED_AGE_S = 900
# A read of the feed that fails is made up for by the last one that did not, while that is this old at most: one
# missed read neither removes the incidents for a cycle nor opens a closed road. HeldFeed.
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
# Lane impact of incident.xml: the lane is blocked.
_BLOCKED = 2

log = logging.getLogger(__name__)

# (feature id, segment index, direction 0/1)
Segment = Tuple[int, int, int]
Point = Tuple[float, float]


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
    """StaleFeed for a feed more than MAX_FEED_AGE_S old or more than runs.MAX_AHEAD_S ahead of |now|."""
    if now - feed_time > MAX_FEED_AGE_S:
        raise StaleFeed(f"The incidents are {int(now - feed_time)} s old")
    if feed_time - now > runs.MAX_AHEAD_S:
        raise StaleFeed(f"The incidents are {int(feed_time - now)} s ahead of the clock")


# Geometry ------------------------------------------------------------------------------------------------------------


def _angle(a: float, b: float) -> float:
    d = abs(a - b) % 360.0
    return min(d, 360.0 - d)


def _project(x: float, y: float, x0: float, y0: float, x1: float, y1: float) -> Tuple[float, float, float, float]:
    """(distance, t in [0, 1], x and y of the nearest point) of the point to the segment."""
    dx, dy = x1 - x0, y1 - y0
    length2 = dx * dx + dy * dy
    t = 0.0 if length2 == 0 else max(0.0, min(1.0, ((x - x0) * dx + (y - y0) * dy) / length2))
    px, py = x0 + t * dx, y0 + t * dy
    return math.hypot(x - px, y - py), t, px, py


class _Site:
    """The roads of a map file about one incident, in metres of a projection about the incident's latitude (the same
    for every region), and the incident at (x, y)."""

    def __init__(self, inc: mndot.Incident, roads: Roads):
        self.roads = roads
        self._kx = matcher.M_PER_DEG * math.cos(math.radians(inc.lat)) / incident_roads.SCALE
        self._ky = matcher.M_PER_DEG / incident_roads.SCALE
        self.x, self.y = self._xy(inc.lat * incident_roads.SCALE, inc.lon * incident_roads.SCALE)

    def _xy(self, lat_e5: float, lon_e5: float) -> Point:
        return lon_e5 * self._kx, lat_e5 * self._ky

    def points(self, road: int) -> List[Point]:
        p = self.roads.points[road]
        return [self._xy(p[i], p[i + 1]) for i in range(0, len(p), 2)]

    def distance(self, a: Point, b: Point) -> float:
        """From the incident to the segment from |a| to |b|."""
        return _project(self.x, self.y, *a, *b)[0]

    def passes(self, road: int, point: Point) -> bool:
        """Whether |road| comes within SAME_PLACE_M of |point|."""
        xy = self.points(road)
        return any(_project(*point, *a, *b)[0] <= SAME_PLACE_M for a, b in zip(xy, xy[1:]))


# Placing -------------------------------------------------------------------------------------------------------------


class _Candidate(NamedTuple):
    dist: float
    road: int
    segment: int
    direction: int
    angle: float
    # The nearest point of the road to the incident.
    px: float
    py: float
    # That point is an end of the road.
    at_end: bool
    route: bool


_ALIASES = dict(matcher.Params().aliases)


def _numbers(route: str) -> frozenset:
    """The numbers a road of |route| may have in its ref: its own, and those of matcher.Params.aliases."""
    number = matcher.route_number(route)
    return frozenset() if number is None else frozenset((number,) + _ALIASES.get(number, ()))


def _direction(bearing: float, heading: float, oneway: bool) -> Optional[Tuple[int, float]]:
    """The direction of travel on a segment at |bearing| that is within MAX_ANGLE_DEG of |heading|, and its angle."""
    forward = _angle(bearing, heading)
    if forward <= MAX_ANGLE_DEG:
        return 0, forward
    backward = _angle(bearing + 180.0, heading)
    if not oneway and backward <= MAX_ANGLE_DEG:
        return 1, backward
    return None


def _nearest_segment(site: _Site, road: int, heading: float, route: bool) -> Optional[_Candidate]:
    """The nearest segment of |road| within MAX_DIST_M with a direction of travel that agrees (the first of equals)."""
    xy = site.points(road)
    # The ends of the road are those of its first and last segment with a length: an export can repeat a point.
    real = [i for i, (p, q) in enumerate(zip(xy, xy[1:])) if p != q]
    best: Optional[_Candidate] = None
    for i, ((x0, y0), (x1, y1)) in enumerate(zip(xy, xy[1:])):
        if x0 == x1 and y0 == y1:
            continue
        dist, t, px, py = _project(site.x, site.y, x0, y0, x1, y1)
        if dist > MAX_DIST_M or (best is not None and dist >= best.dist):
            continue
        travel = _direction(math.degrees(math.atan2(x1 - x0, y1 - y0)), heading, site.roads.oneway[road])
        if travel is None:
            continue
        at_end = (i == real[0] and t == 0.0) or (i == real[-1] and t == 1.0)
        best = _Candidate(dist, road, i, *travel, px, py, at_end, route)
    return best


def _candidates(inc: mndot.Incident, site: _Site) -> List[_Candidate]:
    """Rules 1 and 2: per road its nearest segment that agrees, nearest first; only the roads of the route if any."""
    heading = HEADINGS.get(inc.heading)
    if heading is None:
        return []
    numbers = _numbers(inc.road)
    found = []
    for road in site.roads.near(inc.lat, inc.lon):
        c = _nearest_segment(site, road, heading, bool(numbers & matcher.ref_numbers(site.roads.refs[road])))
        if c is not None:
            found.append(c)
    found.sort(key=lambda c: (c.dist, site.roads.fids[c.road], c.segment))
    return [c for c in found if c.route] or found


def _same_road(a: _Candidate, b: _Candidate, site: _Site) -> bool:
    """Whether one of the two is the next feature of the other's road: nearest to the incident at an end of it that
    lies on the other."""
    return (b.at_end and site.passes(a.road, (b.px, b.py))) or (a.at_end and site.passes(b.road, (a.px, a.py)))


def _joined(site: _Site, a: int, b: int) -> bool:
    """Whether an end of one of the two roads lies on the other."""
    xa, xb = site.points(a), site.points(b)
    return any(site.passes(b, p) for p in (xa[0], xa[-1])) or any(site.passes(a, p) for p in (xb[0], xb[-1]))


def _pieces(best: _Candidate, others: List[_Candidate], site: _Site) -> Set[int]:
    """The roads of |others| that are pieces of the road of |best|, split end to end (a short piece at a bridge).

    A piece is joined (_joined) to |best| or to another piece and nearest to the incident at an end of it; a neighbour
    of |best| is a piece also when |best| is the one nearest at its end. A road beside the incident is nearest at a
    point within it, even if it ends on the main line further on (a collector road that merges): not a piece.
    """
    chain = [best]
    while True:
        more = [c for c in others if c not in chain
                and any((c.at_end or (link is best and best.at_end)) and _joined(site, link.road, c.road)
                        for link in chain)]
        if not more:
            return {c.road for c in chain}
        chain += more


def _parallel(best: _Candidate, found: List[_Candidate], site: _Site) -> bool:
    """Rule 5: whether a road of the route that is not a link, other than the pieces of the road of |best|, runs the
    same way within MAX_DIST_M (all of |found| do)."""
    others = [c for c in found if c.road != best.road and c.route]
    pieces = _pieces(best, others, site)
    return any(not site.roads.link[c.road] for c in others if c.road not in pieces)


def locate(inc: mndot.Incident, roads: Roads) -> Optional[Placement]:
    """Where on |roads| the incident is (rules 1 to 3, and whether a parallel road is there), or None."""
    site = _Site(inc, roads)
    found = _candidates(inc, site)
    if not found:
        return None
    best = found[0]
    if any(other.dist - best.dist <= TIE_M and not _same_road(best, other, site) for other in found[1:]):
        return None
    parallel = best.route and _parallel(best, found, site)
    return Placement(best.dist, (roads.fids[best.road], best.segment, best.direction), best.angle,
                     roads.link[best.road], best.route, parallel)


def place(inc: mndot.Incident, roads: Roads) -> Optional[Segment]:
    """The segment of |roads| the incident is on, or None."""
    placement = locate(inc, roads)
    return None if placement is None else placement.segment


def on_main_line(inc: mndot.Incident, placement: Optional[Placement]) -> bool:
    """Rule 4: whether the incident is published on the segment of |placement|."""
    return (placement is not None and placement.route and not placement.link and inc.lane_code == MAINLINE
            and matcher.parse_route(inc.road)[1] == matcher.MAIN)


def closes(inc: mndot.Incident, placement: Optional[Placement]) -> bool:
    """Rule 5: whether the incident closes the segment of |placement|."""
    return (on_main_line(inc, placement) and not placement.parallel and placement.angle <= MAX_CLOSING_ANGLE_DEG
            and len(inc.lanes) > 0 and all(v == _BLOCKED for v in inc.lanes))


def detail(inc: mndot.Incident) -> str:
    """The detail of the feed, after the lane code in words if that is not the main line."""
    lane = "" if inc.lane_code == MAINLINE else inf.clean(LANE_WORDS.get(inc.lane_code, inc.lane_code))
    lane = lane.encode("utf-8")[:MAX_LANE_WORDS_BYTES].decode("utf-8", "ignore").rstrip()
    if not lane:
        return inc.detail
    return f"{lane}: {inc.detail}" if inf.clean(inc.detail) else lane


def nearest_road_m(inc: mndot.Incident, roads: Roads, limit_m: float = MAX_POINT_DIST_M) -> Optional[float]:
    """The distance to the nearest motorway or trunk road of |roads|, whatever its direction; None beyond |limit_m|."""
    site = _Site(inc, roads)
    distances = (site.distance(a, b) for road in roads.around(inc.lat, inc.lon, limit_m)
                 for xy in (site.points(road),) for a, b in zip(xy, xy[1:]))
    return min((d for d in distances if d <= limit_m), default=None)


# Regions -------------------------------------------------------------------------------------------------------------


def _entry(inc: mndot.Incident, placement: Optional[Placement]) -> inf.Entry:
    """The incident as published: on its segment, with its lanes, if it is on the main line; else a point."""
    main = on_main_line(inc, placement)
    return inf.Entry(inc.kind, inc.lat, inc.lon, placement.segment if main else None, closes(inc, placement),
                     inc.reported, tuple(inc.lanes) if main else (), detail(inc), inc.road, inc.heading, inc.location)


def _placing_region(inc: mndot.Incident, roads: Dict[str, Roads]) -> Optional[Tuple[str, Placement]]:
    """The region whose roads place the incident: a road of the route first, then the nearest, then the name. To the
    centimetre: what is equally far by the numbers of the file is a tie, decided by the name."""
    placed = [(not p.route, round(p.dist, 2), name, p) for name, rs in roads.items()
              for p in (locate(inc, rs),) if p is not None]
    return min(placed, key=lambda p: p[:3])[2:] if placed else None


def _nearest_region(inc: mndot.Incident, roads: Dict[str, Roads]) -> Optional[str]:
    """The region whose nearest road is nearest, within MAX_POINT_DIST_M (the same tie rule)."""
    near = [(round(d, 2), name) for name, rs in roads.items() for d in (nearest_road_m(inc, rs),) if d is not None]
    return min(near)[1] if near else None


def entries(feed: List[mndot.Incident], roads: Dict[str, Roads]) -> Dict[str, List[inf.Entry]]:
    """Rule 6: the incidents of the regions of one map version, by region name, each sorted by incident name."""
    result: Dict[str, List[inf.Entry]] = {name: [] for name in roads}
    for inc in sorted(feed, key=lambda i: i.name):
        placed = _placing_region(inc, roads)
        if placed is not None:
            name, placement = placed
            result[name].append(_entry(inc, placement))
        else:
            name = _nearest_region(inc, roads)
            if name is not None:
                result[name].append(_entry(inc, None))
    return result


def for_regions(feed: List[mndot.Incident], roads: Dict[Key, Roads], keys: Iterable[Key]) -> Dict[Key, List[inf.Entry]]:
    """entries() for every (map version, region) of |keys|, each map version apart. A region without roads has no
    incidents. Of more than MAX_FEED in the feed and inf.MAX_ENTRIES in a region, the most recently reported are
    kept."""
    keys = list(keys)
    if len(feed) > MAX_FEED:
        log.warning("%d incidents in the feed, the %d most recent are placed", len(feed), MAX_FEED)
        feed = sorted(feed, key=lambda i: -i.reported)[:MAX_FEED]
    result: Dict[Key, List[inf.Entry]] = {key: [] for key in keys}
    for version in sorted({v for v, _ in keys}):
        by_name = entries(feed, {r: roads[(v, r)] for v, r in keys if v == version and (v, r) in roads})
        for region, found in by_name.items():
            if len(found) > inf.MAX_ENTRIES:
                log.warning("%d/%s: %d incidents, the %d most recent are published", version, region, len(found),
                            inf.MAX_ENTRIES)
                # Stable: by name among those reported at the same time, and in the order of names.
                kept = sorted(sorted(range(len(found)), key=lambda i: -found[i].reported)[: inf.MAX_ENTRIES])
                found = [found[i] for i in kept]
            result[(version, region)] = found
    return result


# A publishing cycle -------------------------------------------------------------------------------------------------

# The time of the incidents feed and its incidents: mndot.parse_incidents() of what was read. Raises if it cannot.
Feed = Callable[[], Tuple[int, List[mndot.Incident]]]
# The roads incidents are placed on, of the regions asked for at a time, and what is wrong with them, if anything:
# incident_roads.Cache.get.
RoadsOf = Callable[[List[Key], float], Tuple[Dict[Key, Roads], Optional[str]]]
# (map version, region name) -> the incidents of the region and its file.
Files = Dict[Key, Tuple[List[inf.Entry], bytes]]


class Published(NamedTuple):
    files: Files
    # Incidents published, in all regions; None if the feed or anything after it failed.
    count: Optional[int]
    # The type of the exception, None without one; with a feed held over, that of the read and any problem of the
    # roads, joined by "; ".
    error: Optional[str]
    # Incidents published with a segment.
    placed: int
    closing: int
    # The age of the feed used instead of one that could not be read, seconds; None if none was.
    held_s: Optional[int] = None


class HeldFeed:
    """The last incidents feed that was read, of a publisher: (its time, its incidents), or None."""

    def __init__(self) -> None:
        self.feed: Optional[Tuple[int, List[mndot.Incident]]] = None


def empty_files(keys: Iterable[Key], now: float) -> Files:
    """Files without incidents for |keys|, dated as the traffic files."""
    empty = inf.encode([], runs.file_timestamp(now))
    return {key: ([], empty) for key in keys}


def publish(read: Feed, roads_of: RoadsOf, keys: Iterable[Key], now: float,
            held: Optional[HeldFeed] = None) -> Published:
    """The incidents files of the regions |keys| at |now|, dated as the traffic files.

    Incidents are optional, and nothing of them may hurt the traffic: whatever fails (the feed cannot be read or
    parsed, its time is more than MAX_FEED_AGE_S old, the roads, the placing, the encoding) gives files without
    incidents, which say so in the summary. Never raises. With |held|, a feed that cannot be read or parsed is made up
    for by the last one that could, while its own time is HOLD_S old at most; the summary tells the error and the age
    of what was used.
    """
    keys = list(keys)
    timestamp = runs.file_timestamp(now)
    # Before the try: what its except gives cannot fail.
    empty = empty_files(keys, now)
    read_error: Optional[str] = None
    held_s: Optional[int] = None
    try:
        try:
            feed_time, feed = read()
        except Exception as e:
            last = None if held is None else held.feed
            if last is None or not 0 <= now - last[0] <= HOLD_S:
                raise
            feed_time, feed = last
            read_error, held_s = type(e).__name__, int(now - feed_time)
            log.warning("No incidents read: %s; those of the feed of %d s ago are used", read_error, held_s)
        check_feed_time(feed_time, now)
        if held is not None:
            held.feed = (feed_time, feed)
        roads, problem = roads_of(keys, now)
        by_region = for_regions(feed, roads, keys)
        files = {key: (by_region[key], inf.encode(by_region[key], timestamp)) for key in keys}
        published = {(e.lat, e.lon, e.reported, e.road, e.heading) for entries, _ in files.values() for e in entries}
        placed = {(e.lat, e.lon, e.reported, e.road, e.heading) for entries, _ in files.values() for e in entries
                  if e.segment is not None}
        closing = sum(e.closes for entries, _ in files.values() for e in entries)
        return Published(files, len(published), "; ".join(filter(None, (read_error, problem))) or None, len(placed),
                         closing, held_s)
    except Exception as e:
        # The type only, and no traceback: the text may have what the feed sent in it.
        log.warning("No incidents: %s", type(e).__name__)
        return Published(empty, None, type(e).__name__, 0, 0)
