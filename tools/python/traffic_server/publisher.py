"""Turns the speeds of a traffic feed into the traffic files the app downloads."""

import heapq
import logging
import os
import statistics
import tempfile
import time
from typing import Callable, Dict, Iterable, List, NamedTuple, Optional, Tuple

from traffic_server import incident_roads, incidents, matcher, mndot
from traffic_server import incidents_format as inf
from traffic_server import traffic_format as tf

# kSpeedGroupThresholdPercentage of libs/traffic/speed_groups.cpp: up to 8 % of the free-flow speed is G0, ...
_THRESHOLDS = ((8, tf.G0), (16, tf.G1), (33, tf.G2), (58, tf.G3), (83, tf.G4))

MATCH_SUFFIX = ".match.json"
TRAFFIC_SUFFIX = ".traffic"
INCIDENTS_SUFFIX = ".incidents"
# Touched by every cycle that left all files as they should be. The traffic files cannot tell a monitor
# that the publisher is alive: one that did not change keeps its time.
HEARTBEAT_FILE = ".heartbeat"
_TMP_PREFIX = ".tmp-"

# The clock of the feed may be this much ahead of ours. A time stamp further in the future is a mistake,
# and accepting it would make every sample after it look old.
MAX_AHEAD_S = 120

log = logging.getLogger(__name__)

# (map version, region name) -> the road segments of the stations.
Regions = Dict[Tuple[int, str], Dict[str, matcher.Station]]
# The time stamp of the feed and the speed in mph by station.
Sample = Tuple[int, Dict[str, float]]
# (map version, region name) -> the jams the crowd reported there, crowd runs of crowd.parse_state().
CrowdRuns = Dict[Tuple[int, str], List[tf.Run]]
# The time of the incidents feed and its incidents: mndot.parse_incidents() of what was read. Raises if it cannot.
IncidentsFeed = Callable[[], Tuple[int, List[mndot.Incident]]]
# The roads incidents are placed on, of the regions asked for at a time, and what is wrong with them, if anything:
# incident_roads.Cache.get.
IncidentRoadsOf = Callable[[List[Tuple[int, str]], float],
                           Tuple[Dict[Tuple[int, str], incident_roads.Roads], Optional[str]]]
# (map version, region name) -> the incidents of the region and its file.
IncidentFiles = Dict[Tuple[int, str], Tuple[List[inf.Entry], bytes]]


class Incidents(NamedTuple):
    files: IncidentFiles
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


def incident_files(
    read: IncidentsFeed, roads_of: IncidentRoadsOf, keys: Iterable[Tuple[int, str]], now: float,
    held: Optional[HeldFeed] = None,
) -> Incidents:
    """The incidents files of the regions |keys| at |now|, dated as the traffic files.

    Incidents are optional, and nothing of them may hurt the traffic: whatever fails (the feed cannot be read or
    parsed, its time is more than incidents.MAX_FEED_AGE_S old, the roads, the placing, the encoding) gives files
    without incidents, which say so in the summary. Never raises. With |held|, a feed that cannot be read or parsed
    is made up for by the last one that could, while its own time is incidents.HOLD_S old at most; the summary tells
    the error and the age of what was used.
    """
    keys = list(keys)
    timestamp = file_timestamp(now)
    # Before the try: what its except gives cannot fail.
    empty = inf.encode([], timestamp)
    read_error: Optional[str] = None
    held_s: Optional[int] = None
    try:
        try:
            feed_time, feed = read()
        except Exception as e:
            last = None if held is None else held.feed
            if last is None or not 0 <= now - last[0] <= incidents.HOLD_S:
                raise
            feed_time, feed = last
            read_error, held_s = type(e).__name__, int(now - feed_time)
            log.warning("No incidents read: %s; those of the feed of %d s ago are used", read_error, held_s)
        incidents.check_feed_time(feed_time, now)
        if held is not None:
            held.feed = (feed_time, feed)
        roads, problem = roads_of(keys, now)
        by_region = incidents.for_regions(feed, roads, keys)
        files = {key: (by_region[key], inf.encode(by_region[key], timestamp)) for key in keys}
        published = {(e.lat, e.lon, e.reported, e.road, e.heading) for entries, _ in files.values() for e in entries}
        placed = {(e.lat, e.lon, e.reported, e.road, e.heading) for entries, _ in files.values() for e in entries
                  if e.segment is not None}
        closing = sum(e.closes for entries, _ in files.values() for e in entries)
        return Incidents(files, len(published), "; ".join(filter(None, (read_error, problem))) or None, len(placed),
                         closing, held_s)
    except Exception as e:
        # The type only, and no traceback: the text may have what the feed sent in it.
        log.warning("No incidents: %s", type(e).__name__)
        return Incidents({key: ([], empty) for key in keys}, None, type(e).__name__, 0, 0)


def closed_runs(runs: List[tf.Run], entries: List[inf.Entry], name: str) -> Tuple[List[tf.Run], Optional[str]]:
    """with_closures(), or |runs| as they are and the type of the exception if it fails: a region's traffic is
    written whatever happens to its closures."""
    try:
        return with_closures(runs, entries), None
    except Exception as e:
        log.warning("%s: no closures: %s", name, type(e).__name__)
        return runs, type(e).__name__


def with_closures(runs: List[tf.Run], entries: List[inf.Entry]) -> List[tf.Run]:
    """|runs| with a one-segment TEMP_BLOCK run for every entry that closes its segment, which wins over the value
    of the feed and of the crowd there: the runs that had the segment no longer have it."""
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


def _usable_crowd_run(r: tf.Run) -> bool:
    """A jam within its feature: a crowd never closes a road, and "free" (G4 and above) is not published."""
    return r.group < tf.G4 and r.first >= 0 and r.count >= 1 and r.first + r.count <= tf.MAX_SEGMENTS_IN_FEATURE


def merge_crowd(feed: List[tf.Run], crowd_runs: List[tf.Run]) -> List[tf.Run]:
    """The runs of the feed with the jams of the crowd where the feed has no value.

    Per segment and direction the value of the feed wins, whatever it is. Runs of the feed that share a segment
    are resolved as the app reads the file of tf.encode(): in its order, by (fid, reverse, first) and stable, the
    later run counts. A crowd run that is not _usable_crowd_run() is dropped; among crowd runs that share a segment
    the later one counts. The result is ordered by feature, direction and segment, has no segment in two runs, and
    joins consecutive equal segments. It works on intervals: the time is O(n log n) in the number of runs, whatever
    their lengths. Raises ValueError for a run of the feed that tf.encode() would refuse for its segments.
    """
    for r in feed:
        if r.count < 1 or r.first < 0 or r.first + r.count > tf.MAX_SEGMENTS_IN_FEATURE:
            # As tf.encode() would: a broken matching is not left out without a word.
            raise ValueError(f"Segments out of range: {r}")
    usable = [r for r in crowd_runs if _usable_crowd_run(r)]
    ordered_feed = sorted(feed, key=lambda r: (r.fid, r.reverse, r.first))
    # (fid, reverse) -> (first, end, priority, group, crowd); every feed run outranks every crowd run.
    by_road: Dict[Tuple[int, bool], List[Tuple[int, int, int, int, bool]]] = {}
    for priority, r in enumerate(usable + ordered_feed):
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


def load_regions(match_dir: str) -> Regions:
    """Reads <match_dir>/<map version>/<Region>.match.json."""
    regions: Regions = {}
    for version in sorted(os.listdir(match_dir)):
        version_dir = os.path.join(match_dir, version)
        if not version.isdigit() or not os.path.isdir(version_dir):
            continue
        for name in sorted(os.listdir(version_dir)):
            if name.endswith(MATCH_SUFFIX):
                with open(os.path.join(version_dir, name), encoding="utf-8") as f:
                    regions[(int(version), name[: -len(MATCH_SUFFIX)])] = matcher.from_json(f.read())
    return regions


# The timestamp of a traffic file moves in steps of this many seconds. Within a step, traffic that
# does not change is the same file, which is not written again and for which the web server answers
# "not modified". The app takes traffic older than 15 minutes for none (TrafficInfo::kMaxDataAgeSec),
# so three steps may be missed before it does.
REFRESH_S = 300


def file_timestamp(now: float) -> int:
    """What a traffic file made at |now| says about when it was made."""
    return int(now // REFRESH_S) * REFRESH_S


def _write_file(path: str, data: bytes, out_dir: str) -> bool:
    try:
        with open(path, "rb") as f:
            if f.read() == data:
                return False
    except FileNotFoundError:
        pass
    # The temporary file is outside of what the web server serves by name.
    fd, tmp = tempfile.mkstemp(dir=out_dir, prefix=_TMP_PREFIX)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        os.chmod(tmp, 0o644)
        os.replace(tmp, path)
    except BaseException:
        os.unlink(tmp)
        raise
    return True


def write_files(
    regions: Regions,
    speeds: Dict[str, float],
    out_dir: str,
    now: Optional[float] = None,
    crowd: Optional[CrowdRuns] = None,
    incident_files: Optional[IncidentFiles] = None,
) -> Tuple[int, int]:
    """Writes <out_dir>/<map version>/<Region>.traffic, with the jams of |crowd| merged in (see merge_crowd()) and
    the closures of |incident_files| (see with_closures()), and with these <Region>.incidents beside it.
    Returns the numbers of traffic files that changed and that failed; an incidents file is not counted.

    A file is replaced in one step, so a web server never sends half of it, and a file that
    did not change is left alone, so the web server keeps answering "not modified". The files say
    that they were made at |now|, by default the clock of this machine: see file_timestamp().
    """
    timestamp = file_timestamp(time.time() if now is None else now)
    changed = failed = 0
    for (version, region), matching in regions.items():
        # A region that cannot be written must not keep the others from being written.
        try:
            runs, problem = runs_with_crowd(build_runs(matching, speeds), (crowd or {}).get((version, region), []))
            if problem:
                log.warning("%d/%s: %s", version, region, problem)
            incident = None if incident_files is None else incident_files.get((version, region))
            if incident is not None:
                runs = closed_runs(runs, incident[0], f"{version}/{region}")[0]
            data = tf.encode(runs, timestamp)
            version_dir = os.path.join(out_dir, str(version))
            os.makedirs(version_dir, exist_ok=True)
            changed += _write_file(os.path.join(version_dir, region + TRAFFIC_SUFFIX), data, out_dir)
            if incident is not None:
                try:
                    _write_file(os.path.join(version_dir, region + INCIDENTS_SUFFIX), incident[1], out_dir)
                except OSError as e:
                    # Not a failure of the traffic.
                    log.warning("Cannot write the incidents of %d/%s: %s", version, region, type(e).__name__)
        except Exception as e:
            failed += 1
            log.error("Cannot publish %d/%s: %s", version, region, e, exc_info=not isinstance(e, (OSError, ValueError)))
    return changed, failed


def publish(regions: Regions, speeds: Dict[str, float], out_dir: str) -> int:
    """write_files() for those who only want the number of files that changed."""
    return write_files(regions, speeds, out_dir)[0]


def remove_leftovers(out_dir: str) -> None:
    """Removes the temporary files of a publisher that was killed while it wrote."""
    try:
        names = os.listdir(out_dir)
    except FileNotFoundError:
        return
    for name in names:
        if name.startswith(_TMP_PREFIX):
            try:
                os.unlink(os.path.join(out_dir, name))
            except OSError as e:
                log.warning("Cannot remove %s: %s", name, e)


def _touch(path: str) -> None:
    try:
        with open(path, "ab"):
            pass
        os.utime(path)
    except OSError as e:
        log.error("Cannot touch %s: %s", path, e)


class Publisher:
    """Asks the feed for a sample and writes the traffic files, cycle after cycle.

    Whether the feed has stopped is judged by when a sample with a new time stamp last arrived, on
    the monotonic clock. Neither the clock of the feed nor that of this machine has to be right for that.
    """

    def __init__(
        self,
        regions: Regions,
        out_dir: str,
        read: Callable[[], Optional[Sample]],
        window_s: int,
        max_age_s: int,
        clock: Callable[[], float] = time.time,
        monotonic: Callable[[], float] = time.monotonic,
        crowd: Optional[Callable[[float], CrowdRuns]] = None,
        read_incidents: Optional[IncidentsFeed] = None,
        incident_roads: Optional[IncidentRoadsOf] = None,
    ):
        """|read| returns a sample, or None if the feed has nothing new, or raises. |crowd| returns the crowd runs
        to merge in at the time it is given, every cycle; nothing of the crowd without it. With |read_incidents| and
        |incident_roads| every cycle writes the incidents files too (see incident_files())."""
        self._regions = regions
        self._out_dir = out_dir
        self._read = read
        self._max_age_s = max_age_s
        self._clock = clock
        self._monotonic = monotonic
        self._crowd = crowd
        self._read_incidents = read_incidents
        self._incident_roads = incident_roads
        self._held = HeldFeed()
        self._smoother = Smoother(window_s)
        # Until the first sample, the start stands for it: a feed that never answers is stale too.
        self._news_at = monotonic()
        self._stale = False
        self._behind = False

    def _accept(self, timestamp: int, speeds: Dict[str, float]) -> None:
        latest = self._smoother.latest
        now = self._clock()
        if latest is not None and timestamp == latest:
            # The same sample again, from a server without ETag.
            return
        if latest is not None and timestamp < latest:
            log.warning("Sample ignored: its time stamp is %d s older than that of the last one", latest - timestamp)
            return
        if timestamp > now + MAX_AHEAD_S:
            log.warning("Sample ignored: its time stamp is %d s ahead of the clock of this machine", timestamp - now)
            return
        self._smoother.add(timestamp, speeds)
        self._news_at = self._monotonic()
        log.info("Sample of %sZ: %d stations with a speed", time.strftime("%H:%M:%S", time.gmtime(timestamp)), len(speeds))

        # Published all the same: the sample is new to us. But someone should look at the clocks.
        behind = now - timestamp > self._max_age_s
        if behind and not self._behind:
            log.warning(
                "The time stamp of the feed is %d s behind the clock of this machine: "
                "the feed sends an old sample, or one of the two clocks is wrong",
                now - timestamp,
            )
        self._behind = behind

    def _speeds(self) -> Dict[str, float]:
        """No speeds at all if the feed has stopped: old traffic is worse than no traffic."""
        latest = self._smoother.latest
        stale = self._monotonic() - self._news_at > self._max_age_s
        if stale and not self._stale:
            log.warning("No new sample from the feed for more than %d s: publishing no traffic", self._max_age_s)
        elif self._stale and not stale:
            log.info("The feed is back")
        self._stale = stale
        return {} if stale or latest is None else self._smoother.speeds(latest)

    def cycle(self) -> None:
        try:
            sample = self._read()
            if sample is not None:
                timestamp, speeds = sample
                self._accept(timestamp, speeds)
        except (OSError, ValueError) as e:
            # The last samples stay in use until they are too old.
            log.warning("No new sample: %s", e)
        except Exception:
            # Not a reason to skip the writing below: it is what empties the files of a feed that stopped.
            log.exception("No new sample")

        speeds = self._speeds()
        now = self._clock()
        crowd: CrowdRuns = {}
        if self._crowd is not None:
            try:
                crowd = self._crowd(now)
            except Exception:
                # The traffic of the feed is published all the same.
                log.exception("No crowd runs")
        files = None
        if self._read_incidents is not None and self._incident_roads is not None:
            found = incident_files(self._read_incidents, self._incident_roads, self._regions, now, self._held)
            files = found.files
            if found.count is not None:
                log.info("%d incidents, %d on a segment, %d closing it", found.count, found.placed, found.closing)
        changed, failed = write_files(self._regions, speeds, self._out_dir, now, crowd, files)
        log.info("%d stations with a speed, %d of %d files changed", len(speeds), changed, len(self._regions))
        if not failed:
            _touch(os.path.join(self._out_dir, HEARTBEAT_FILE))

    def clear(self) -> None:
        """Writes "no traffic" for every region, and no incidents if it publishes them."""
        now = self._clock()
        files = None
        if self._read_incidents is not None:
            empty = inf.encode([], file_timestamp(now))
            files = {key: ([], empty) for key in self._regions}
        changed, failed = write_files(self._regions, {}, self._out_dir, now, None, files)
        log.info("No traffic: %d of %d files changed, %d failed", changed, len(self._regions), failed)

    def run(self, interval_s: float, sleep: Callable[[float], None] = time.sleep) -> None:
        """A cycle every |interval_s| seconds. Does not return: only a signal ends it, as an exception.

        Whatever ends it, the files say "no traffic" afterwards: nobody would replace the last jam.
        """
        try:
            while True:
                started = self._monotonic()
                try:
                    self.cycle()
                except Exception:
                    log.exception("The cycle failed")
                sleep(max(1.0, interval_s - (self._monotonic() - started)))
        finally:
            self.clear()
