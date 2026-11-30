"""The runs of a traffic file, whatever the publisher writes it to: the speeds of the feed, with the jams of the crowd
merged in, the stations without a speed estimated from their neighbours and the closures of the incidents cut out.

Both publishers, publisher.Publisher (a directory, a process that keeps running) and cloud.run_once (a bucket, one
cycle per call), take a sample by accept_sample() and make every file by traffic_file().
"""

import heapq
import logging
import statistics
import time
from typing import Dict, List, NamedTuple, Optional, Tuple

from traffic_server import crowd, matcher
from traffic_server import incidents_format as inf
from traffic_server import traffic_format as tf

# kSpeedGroupThresholdPercentage of libs/traffic/speed_groups.cpp: up to 8 % of the free-flow speed is G0, ...
_THRESHOLDS = ((8, tf.G0), (16, tf.G1), (33, tf.G2), (58, tf.G3), (83, tf.G4))

# The clock of the feed may be this much ahead of ours. A time stamp further in the future is a mistake,
# and accepting it would make every sample after it look old.
MAX_AHEAD_S = 120

# The timestamp of a traffic file moves in steps of this many seconds. Within a step, traffic that
# does not change is the same file, which is not written again and for which the web server answers
# "not modified". The app takes traffic older than 15 minutes for none (TrafficInfo::kMaxDataAgeSec),
# so three steps may be missed before it does.
REFRESH_S = 300

# A station without a speed is estimated from the nearest stations with one on its corridor, if there is one on
# each side at most this many metres away. The matching says 3 km for how far a station's speed holds along the
# road (matcher.Params.max_reach_m); between two stations that agree or differ, less is a guess already.
FILL_MAX_M = 2000

# The names of the files, the same in a directory and in a store: <map version>/<Region> and one of these.
MATCH_SUFFIX = ".match.json"
TRAFFIC_SUFFIX = ".traffic"
INCIDENTS_SUFFIX = ".incidents"
# Where the match files are in the private store of the serverless publisher (cloud), which rematch writes.
MATCH_PREFIX = "match/"

log = logging.getLogger(__name__)

# (map version, region name) -> the road segments of the stations.
Regions = Dict[Tuple[int, str], Dict[str, matcher.Station]]
# The time stamp of the feed and the speed in mph by station.
Sample = Tuple[int, Dict[str, float]]
# (map version, region name) -> the jams the crowd reported there, crowd runs of crowd.parse_state().
CrowdRuns = crowd.StateRuns


def file_timestamp(now: float) -> int:
    """What a traffic file made at |now| says about when it was made."""
    return int(now // REFRESH_S) * REFRESH_S


def speed_group(speed_mph: float, limit_mph: float) -> Optional[int]:
    """The speed limit at the station stands for the free-flow speed."""
    if limit_mph <= 0:
        return None
    percent = 100.0 * speed_mph / limit_mph
    for threshold, group in _THRESHOLDS:
        if percent <= threshold:
            return group
    return tf.G5


class Smoother:
    """The median speed of every station over the last samples: a single slow vehicle is not a jam."""

    def __init__(self, window_s: int):
        self._window_s = window_s
        self._samples: Dict[int, Dict[str, float]] = {}

    @property
    def latest(self) -> Optional[int]:
        return max(self._samples, default=None)

    @property
    def samples(self) -> Dict[int, Dict[str, float]]:
        """What it holds, for a publisher that does not live from one cycle to the next. See cloud.py."""
        return self._samples

    def add(self, timestamp: int, speeds: Dict[str, float]) -> None:
        self._samples[timestamp] = dict(speeds)
        newest = max(self._samples)
        for t in [t for t in self._samples if t < newest - self._window_s]:
            del self._samples[t]

    def speeds(self, now: int) -> Dict[str, float]:
        by_station: Dict[str, List[float]] = {}
        for t, sample in self._samples.items():
            if now - self._window_s <= t <= now:
                for station, speed in sample.items():
                    by_station.setdefault(station, []).append(speed)
        return {station: statistics.median(values) for station, values in by_station.items()}


def accept_sample(smoother: Smoother, timestamp: int, speeds: Dict[str, float], now: float, clock: str) -> bool:
    """Adds the sample to |smoother| unless it is the last one again (a server without ETag, or a new instance), older
    than that, or more than MAX_AHEAD_S ahead of |now|, the clock of |clock|. Whether it was added."""
    latest = smoother.latest
    if latest is not None and timestamp == latest:
        return False
    if latest is not None and timestamp < latest:
        log.warning("Sample ignored: its time stamp is %d s older than that of the last one", latest - timestamp)
        return False
    if timestamp > now + MAX_AHEAD_S:
        log.warning("Sample ignored: its time stamp is %d s ahead of the clock of %s", timestamp - now, clock)
        return False
    smoother.add(timestamp, speeds)
    log.info("Sample of %sZ: %d stations with a speed", time.strftime("%H:%M:%S", time.gmtime(timestamp)), len(speeds))
    return True


def build_runs(matching: Dict[str, matcher.Station], speeds: Dict[str, float]) -> List[tf.Run]:
    runs = []
    for station_id, station in matching.items():
        if station_id not in speeds:
            continue
        group = speed_group(speeds[station_id], station.limit_mph)
        if group is None:
            continue
        runs.extend(tf.Run(fid, first, count, reverse, group) for fid, first, count, reverse in station.runs)
    return runs


def _fraction(matching: Dict[str, matcher.Station], speeds: Dict[str, float], station_id: str) -> Optional[float]:
    """The speed of a station as a fraction of its limit; None for a station without a value: no speed in |speeds|,
    or no limit to tell its speed group by."""
    station = matching.get(station_id)
    if station is None or station_id not in speeds or speed_group(speeds[station_id], station.limit_mph) is None:
        return None
    return speeds[station_id] / station.limit_mph


def _nearest_value(matching: Dict[str, matcher.Station], speeds: Dict[str, float], station_id: str,
                   side: int) -> Optional[Tuple[str, float, int]]:
    """(station id, _fraction(), metres away) of the nearest station with a value on a side of a station, 0 upstream
    and 1 downstream, or None: the corridor breaks or ends first, or FILL_MAX_M do. Stations without a value on the
    way are passed over, with their distance."""
    metres = 0
    seen = {station_id}
    while True:
        station = matching.get(station_id)
        step = station.near[side] if station is not None and station.near is not None else None
        if step is None:
            return None
        station_id, away = step
        metres += away
        # A station twice: neighbours that do not make a line, in a file that was not written by the matcher.
        if metres > FILL_MAX_M or station_id in seen:
            return None
        seen.add(station_id)
        fraction = _fraction(matching, speeds, station_id)
        if fraction is not None:
            return station_id, fraction, metres


def estimates(matching: Dict[str, matcher.Station], speeds: Dict[str, float]) -> Dict[str, int]:
    """The speed group of every station that has road segments and no value, estimated from its neighbours.

    It takes a station with a value on each side (_nearest_value()), and two different ones: one side says nothing
    about where a jam ends, and no value is better than a guess. The estimate is the fraction of the limit,
    interpolated by distance, f = (f_up * d_down + f_down * d_up) / (d_up + d_down), as a speed at the station's own
    limit; the mean of the two where there is no distance. It is never outside the two fractions, whatever the
    distances of the file. Several stations without a value in a row are each estimated from the same two with one.
    A matching without Station.near (a match file of before it) gives none.
    """
    groups = {}
    for station_id, station in matching.items():
        if not station.runs or station.near is None or station.limit_mph <= 0:
            continue
        if _fraction(matching, speeds, station_id) is not None:
            continue
        up = _nearest_value(matching, speeds, station_id, 0)
        down = _nearest_value(matching, speeds, station_id, 1)
        if up is None or down is None or up[0] == down[0]:
            continue
        (_, f_up, d_up), (_, f_down, d_down) = up, down
        fraction = (f_up * d_down + f_down * d_up) / (d_up + d_down) if d_up + d_down else (f_up + f_down) / 2
        fraction = max(min(f_up, f_down), min(max(f_up, f_down), fraction))
        group = speed_group(fraction * station.limit_mph, station.limit_mph)
        if group is not None:
            groups[station_id] = group
    return groups


def _in_feature(r: tf.Run) -> bool:
    """Whether the segments of a run are some that a feature can have: what tf.encode() takes."""
    return r.first >= 0 and r.count >= 1 and r.first + r.count <= tf.MAX_SEGMENTS_IN_FEATURE


def _check_in_feature(runs: List[tf.Run]) -> None:
    """ValueError for a run that tf.encode() would refuse for its segments: the runs of a broken matching are not
    left out without a word, wherever they are layered (_layered() would take them as they are)."""
    for r in runs:
        if not _in_feature(r):
            raise ValueError(f"Segments out of range: {r}")


def _usable_crowd_run(r: tf.Run) -> bool:
    """A jam within its feature: a crowd never closes a road, and "free" (G4 and above) is not published."""
    return r.group < tf.G4 and _in_feature(r)


def merge_crowd(feed: List[tf.Run], crowd_runs: List[tf.Run]) -> List[tf.Run]:
    """The runs of the feed with the jams of the crowd where the feed has no value.

    Per segment and direction the value of the feed wins, whatever it is. Runs of the feed that share a segment
    are resolved as the app reads the file of tf.encode(): in its order, by (fid, reverse, first) and stable, the
    later run counts. A crowd run that is not _usable_crowd_run() is dropped; among crowd runs that share a segment
    the later one counts. The result is ordered by feature, direction and segment, has no segment in two runs, and
    joins consecutive equal segments. It works on intervals: the time is O(n log n) in the number of runs, whatever
    their lengths. Raises ValueError for a run of the feed that tf.encode() would refuse for its segments.
    """
    _check_in_feature(feed)
    return _layered([r for r in crowd_runs if _usable_crowd_run(r)], _in_file_order(feed))


def _in_file_order(runs: List[tf.Run]) -> List[tf.Run]:
    """As tf.encode() orders them, and so as the app reads them: of runs that share a segment the later one counts."""
    return sorted(runs, key=lambda r: (r.fid, r.reverse, r.first))


def _layered(below: List[tf.Run], above: List[tf.Run]) -> List[tf.Run]:
    """One value per segment and direction: that of the last run of |above| that has the segment, or else of the last
    of |below|. The result is as merge_crowd() says."""
    # (fid, reverse) -> (first, end, priority, group, crowd); every run of |above| outranks every run of |below|.
    by_road: Dict[Tuple[int, bool], List[Tuple[int, int, int, int, bool]]] = {}
    for priority, r in enumerate(below + above):
        by_road.setdefault((r.fid, r.reverse), []).append((r.first, r.first + r.count, priority, r.group, r.crowd))
    merged: List[tf.Run] = []
    for (fid, reverse), intervals in sorted(by_road.items()):
        intervals.sort()
        bounds = sorted({i[0] for i in intervals} | {i[1] for i in intervals})
        active: List[Tuple[int, int, int, bool]] = []  # a heap of (-priority, end, group, crowd)
        n = 0
        for start, stop in zip(bounds, bounds[1:]):
            while n < len(intervals) and intervals[n][0] <= start:
                first, end, priority, group, crowd = intervals[n]
                heapq.heappush(active, (-priority, end, group, crowd))
                n += 1
            while active and active[0][1] <= start:
                heapq.heappop(active)
            if not active:
                continue
            _, _, group, crowd = active[0]
            last = merged[-1] if merged else None
            if (last is not None and (last.fid, last.reverse, last.group, last.crowd) == (fid, reverse, group, crowd)
                    and last.first + last.count == start):
                merged[-1] = last._replace(count=stop - last.first)
            else:
                merged.append(tf.Run(fid, start, stop - start, reverse, group, crowd))
    return merged


def runs_with_crowd(feed: List[tf.Run], crowd_runs: List[tf.Run]) -> Tuple[List[tf.Run], Optional[str]]:
    """The runs of a file, and why the crowd runs were left out, or None.

    The crowd state is not to be trusted, and the feed's traffic is never worse off for it: crowd runs that, with
    the feed's, could exceed MAX_SEGMENTS are left out before any work, and so are crowd runs for which the merge
    fails in any way. Without crowd runs the runs of the feed are as they were.
    """
    if not crowd_runs:
        return feed, None
    try:
        segments = sum(r.count for r in feed) + sum(r.count for r in crowd_runs if _usable_crowd_run(r))
        if segments > tf.MAX_SEGMENTS:
            return feed, f"crowd runs left out: with them more than {tf.MAX_SEGMENTS} segments"
        return merge_crowd(feed, crowd_runs), None
    except Exception as e:
        # A feed run that tf.encode() refuses is refused there, as without the crowd.
        return feed, f"crowd runs left out: {type(e).__name__}"


def filled(runs: List[tf.Run], estimated: List[tf.Run]) -> List[tf.Run]:
    """|runs| with those of |estimated| on the segments that have no value in |runs|, of the feed or of the crowd.
    Without |estimated| the runs are as they were. Raises ValueError as merge_crowd() does, for a run of either."""
    if not estimated:
        return runs
    _check_in_feature(runs)
    _check_in_feature(estimated)
    return _layered(estimated, _in_file_order(runs))


def runs_with_estimates(runs: List[tf.Run], matching: Dict[str, matcher.Station], speeds: Dict[str, float],
                        name: str) -> Tuple[List[tf.Run], int]:
    """filled() with the runs of estimates(), and the number of stations estimated.

    What is measured is never worse off for the estimates: if they fail in any way, or could take the runs beyond
    tf.MAX_SEGMENTS, which the app would refuse whole, |runs| are returned as they were, with 0 and a warning that
    names |name|.
    """
    try:
        groups = estimates(matching, speeds)
        estimated = [tf.Run(fid, first, count, reverse, group) for station_id, group in groups.items()
                     for fid, first, count, reverse in matching[station_id].runs]
        if not estimated:
            return runs, 0
        if _segments(runs) + _segments(estimated) > tf.MAX_SEGMENTS:
            log.warning("%s: no estimates: with them more than %d segments", name, tf.MAX_SEGMENTS)
            return runs, 0
        return filled(runs, estimated), len(groups)
    except Exception as e:
        # A run that tf.encode() refuses is refused there, as without the estimates.
        log.warning("%s: no estimates: %s", name, type(e).__name__)
        return runs, 0


def with_closures(runs: List[tf.Run], entries: List[inf.Entry]) -> List[tf.Run]:
    """|runs| with a one-segment TEMP_BLOCK run for every entry that closes its segment, which wins over the value
    of the feed, of the crowd and of an estimate there: the runs that had the segment no longer have it."""
    closed = sorted({(e.segment[0], bool(e.segment[2]), e.segment[1]) for e in entries
                     if e.closes and e.segment is not None})
    if not closed:
        return runs
    by_road: Dict[Tuple[int, bool], List[int]] = {}
    for fid, reverse, index in closed:
        by_road.setdefault((fid, reverse), []).append(index)
    result = []
    for r in runs:
        cut = [i for i in by_road.get((r.fid, r.reverse), ()) if r.first <= i < r.first + r.count]
        start = r.first
        for i in cut:
            if i > start:
                result.append(r._replace(first=start, count=i - start))
            start = i + 1
        if start < r.first + r.count:
            result.append(r._replace(first=start, count=r.first + r.count - start))
    result.extend(tf.Run(fid, index, 1, reverse, tf.TEMP_BLOCK) for fid, reverse, index in closed)
    return result


def closed_runs(runs: List[tf.Run], entries: List[inf.Entry], name: str) -> Tuple[List[tf.Run], Optional[str]]:
    """with_closures(), or |runs| as they are and the type of the exception if it fails: a region's traffic is
    written whatever happens to its closures."""
    try:
        return with_closures(runs, entries), None
    except Exception as e:
        log.warning("%s: no closures: %s", name, type(e).__name__)
        return runs, type(e).__name__


class TrafficFile(NamedTuple):
    runs: List[tf.Run]
    data: bytes
    # Why the crowd runs were left out, or None: not a failure, the file has the feed's traffic.
    crowd_problem: Optional[str]
    # The type of the exception of the closures, or None.
    closure_problem: Optional[str]
    # How many stations without a speed have an estimate in the file (estimates()).
    filled_stations: int = 0


def traffic_file(matching: Dict[str, matcher.Station], speeds: Dict[str, float], crowd_runs: List[tf.Run],
                 entries: Optional[List[inf.Entry]], timestamp: int, name: str) -> TrafficFile:
    """The traffic file of a region, named |name| in the log: the runs of |speeds| on |matching|, with |crowd_runs|
    merged in (runs_with_crowd()), then the stations without a speed estimated on the segments that still have no
    value (runs_with_estimates()) and, with the incidents |entries|, the closures (closed_runs()).

    Per segment: the value of the feed, then that of the crowd, then the estimate; a closure wins over all. An
    estimate is published like any value. The app would refuse a file beyond tf.MAX_SEGMENTS whole, and what counts
    least gives way first: the estimates, then the crowd runs, and only if the closures do not fit with the feed
    alone the closures (closure_problem "TooManySegments"; what fitted without them stays). Raises what build_runs()
    and tf.encode() raise: a failure of the region (only a feed beyond tf.MAX_SEGMENTS on its own)."""
    feed = build_runs(matching, speeds)
    with_crowd, crowd_problem = runs_with_crowd(feed, crowd_runs)
    runs, filled_stations = runs_with_estimates(with_crowd, matching, speeds, name)
    closure_problem = None
    if entries is not None:
        # From all of it down to the feed alone.
        for base in (runs, with_crowd, feed):
            closed, closure_problem = closed_runs(base, entries, name)
            if _segments(closed) <= tf.MAX_SEGMENTS:
                break
        else:
            base = None
        if base is None:
            log.warning("%s: no closures: with them more than %d segments", name, tf.MAX_SEGMENTS)
            closure_problem = "TooManySegments"
        else:
            if filled_stations and base is not runs:
                log.warning("%s: no estimates: with them and the closures more than %d segments", name,
                            tf.MAX_SEGMENTS)
                filled_stations = 0
            if base is feed and with_crowd is not feed:
                crowd_problem = f"crowd runs left out: with them and the closures more than {tf.MAX_SEGMENTS} segments"
            runs = closed
    if crowd_problem:
        log.warning("%s: %s", name, crowd_problem)
    return TrafficFile(runs, tf.encode(runs, timestamp), crowd_problem, closure_problem, filled_stations)


def _segments(runs: List[tf.Run]) -> int:
    return sum(r.count for r in runs)
