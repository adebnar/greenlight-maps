"""Places the incidents of the feed on the roads of a map file, and tells which close their road.

The rules are those of docs/superpowers/specs/2026-11-29-traffic-project-2b-incidents.md ("On the server"):

- An incident is placed on the nearest segment of a motorway or trunk road (links included) within MAX_DIST_M whose
  direction of travel is within MAX_ANGLE_DEG of the heading of the incident. A one-way road is travelled along its
  points (direction 0), a two-way road in both directions.
- Two roads that are both within TIE_M of the nearest distance are a tie, and the incident is not placed: a frontage
  road, a ramp beside the main road. The next feature of the same road is no tie: a road whose nearest point is an
  end of it that lies on the nearest road (within SAME_PLACE_M) continues it.
- An incident closes its segment if it was placed, is on the main line and blocks every travel lane.
"""

import logging
import math
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

from traffic_server import incident_roads, mndot
from traffic_server import incidents_format as inf
from traffic_server.incident_roads import Key, Roads

MAX_DIST_M = 40.0
MAX_ANGLE_DEG = 60.0
TIE_M = 5.0
SAME_PLACE_M = 1.0
# The feed is written every 30 s; one older than this is of a feed that stopped. One further ahead of our clock is a
# mistake (publisher.MAX_AHEAD_S).
MAX_FEED_AGE_S = 900
MAX_FEED_AHEAD_S = 120
HEADINGS = {"NB": 0.0, "EB": 90.0, "SB": 180.0, "WB": 270.0}
MAINLINE = "Mainline"

log = logging.getLogger(__name__)

# (feature id, segment index, direction 0/1)
Segment = Tuple[int, int, int]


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


class _Candidate:
    __slots__ = ("dist", "road", "segment", "direction", "px", "py", "at_end")

    def __init__(self, dist, road, segment, direction, px, py, at_end):
        self.dist, self.road, self.segment, self.direction = dist, road, segment, direction
        self.px, self.py, self.at_end = px, py, at_end


def _xy(roads: Roads, road: int) -> List[Tuple[float, float]]:
    p = roads.points[road]
    return [roads.xy(p[i], p[i + 1]) for i in range(0, len(p), 2)]


def _project(x: float, y: float, x0: float, y0: float, x1: float, y1: float) -> Tuple[float, float, float, float]:
    """(distance, t in [0, 1], x and y of the nearest point) of the point to the segment."""
    dx, dy = x1 - x0, y1 - y0
    length2 = dx * dx + dy * dy
    t = 0.0 if length2 == 0 else max(0.0, min(1.0, ((x - x0) * dx + (y - y0) * dy) / length2))
    px, py = x0 + t * dx, y0 + t * dy
    return math.hypot(x - px, y - py), t, px, py


def _candidates(inc: mndot.Incident, roads: Roads) -> List[_Candidate]:
    """Per road the nearest segment within MAX_DIST_M with a direction that agrees, nearest first."""
    heading = HEADINGS.get(inc.heading)
    if heading is None:
        return []
    x, y = roads.xy(inc.lat * incident_roads.SCALE, inc.lon * incident_roads.SCALE)
    found = []
    for road in roads.near(inc.lat, inc.lon):
        xy = _xy(roads, road)
        best: Optional[_Candidate] = None
        for i, ((x0, y0), (x1, y1)) in enumerate(zip(xy, xy[1:])):
            if x0 == x1 and y0 == y1:
                continue
            dist, t, px, py = _project(x, y, x0, y0, x1, y1)
            if dist > MAX_DIST_M or (best is not None and dist >= best.dist):
                continue
            bearing = math.degrees(math.atan2(x1 - x0, y1 - y0))
            if _angle(bearing, heading) <= MAX_ANGLE_DEG:
                direction = 0
            elif not roads.oneway[road] and _angle(bearing + 180.0, heading) <= MAX_ANGLE_DEG:
                direction = 1
            else:
                continue
            at_end = (i == 0 and t == 0.0) or (i == len(xy) - 2 and t == 1.0)
            best = _Candidate(dist, road, i, direction, px, py, at_end)
        if best is not None:
            found.append(best)
    found.sort(key=lambda c: (c.dist, roads.fids[c.road], c.segment))
    return found


def _on(roads: Roads, road: int, px: float, py: float) -> bool:
    xy = _xy(roads, road)
    return any(_project(px, py, *a, *b)[0] <= SAME_PLACE_M for a, b in zip(xy, xy[1:]))


def _place(inc: mndot.Incident, roads: Roads) -> Optional[Tuple[float, Segment]]:
    found = _candidates(inc, roads)
    if not found:
        return None
    best = found[0]
    for other in found[1:]:
        if other.dist - best.dist > TIE_M:
            break
        if other.at_end and _on(roads, best.road, other.px, other.py):
            # The same road, in the next feature.
            continue
        if best.at_end and _on(roads, other.road, best.px, best.py):
            continue
        return None
    return best.dist, (roads.fids[best.road], best.segment, best.direction)


def place(inc: mndot.Incident, roads: Roads) -> Optional[Segment]:
    """The segment of |roads| the incident is on, or None. See the rules above."""
    placed = _place(inc, roads)
    return None if placed is None else placed[1]


def closes(inc: mndot.Incident, placed: Optional[Segment]) -> bool:
    return placed is not None and inc.lane_code == MAINLINE and len(inc.lanes) > 0 and all(v == 2 for v in inc.lanes)


def _entry(inc: mndot.Incident, placed: Optional[Segment]) -> inf.Entry:
    return inf.Entry(inc.kind, inc.lat, inc.lon, placed, closes(inc, placed), inc.reported, tuple(inc.lanes),
                     inc.detail, inc.road, inc.heading, inc.location)


def entries(feed: List[mndot.Incident], roads: Roads, bounds: Sequence[Roads]) -> List[inf.Entry]:
    """The incidents of one region, sorted by name. |bounds| are the roads of the other regions of the map version.

    An incident belongs to the region whose roads place it (to every one that places it at the same distance, the
    nearest otherwise), else, as a point, to every region whose roads' bounding box contains it.
    """
    result = []
    for inc in sorted(feed, key=lambda i: i.name):
        here = _place(inc, roads)
        elsewhere = [p for p in (_place(inc, other) for other in bounds) if p is not None]
        if here is not None:
            if all(here[0] <= p[0] for p in elsewhere):
                result.append(_entry(inc, here[1]))
        elif not elsewhere and roads.contains(inc.lat, inc.lon):
            result.append(_entry(inc, None))
    return result


def for_regions(feed: List[mndot.Incident], roads: Dict[Key, Roads], keys: Iterable[Key]) -> Dict[Key, List[inf.Entry]]:
    """entries() for every (map version, region) of |keys|, against the other regions of its map version. A region
    without roads has no incidents. Of more than inf.MAX_ENTRIES, the most recently reported are kept."""
    keys = list(keys)
    result = {}
    for key in keys:
        if key not in roads:
            result[key] = []
            continue
        others = [roads[k] for k in keys if k != key and k[0] == key[0] and k in roads]
        found = entries(feed, roads[key], others)
        if len(found) > inf.MAX_ENTRIES:
            log.warning("%d/%s: %d incidents, the %d most recent are published", key[0], key[1], len(found),
                        inf.MAX_ENTRIES)
            # Stable: by name among those reported at the same time.
            recent = set(map(id, sorted(found, key=lambda e: -e.reported)[: inf.MAX_ENTRIES]))
            found = [e for e in found if id(e) in recent]
        result[key] = found
    return result
