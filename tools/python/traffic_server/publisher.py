"""Turns the speeds of a traffic feed into the traffic files the app downloads."""

import logging
import os
import statistics
import tempfile
import time
from typing import Callable, Dict, List, Optional, Tuple

from traffic_server import matcher
from traffic_server import traffic_format as tf

# kSpeedGroupThresholdPercentage of libs/traffic/speed_groups.cpp: up to 8 % of the free-flow speed is G0, ...
_THRESHOLDS = ((8, tf.G0), (16, tf.G1), (33, tf.G2), (58, tf.G3), (83, tf.G4))

MATCH_SUFFIX = ".match.json"
TRAFFIC_SUFFIX = ".traffic"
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


def merge_crowd(feed: List[tf.Run], crowd_runs: List[tf.Run]) -> List[tf.Run]:
    """The runs of the feed with the jams of the crowd where the feed has no value.

    Per segment and direction the value of the feed wins, whatever it is; among runs of the feed that share a
    segment the later one counts, as in the file. A crowd run that is no jam (G4 and above: a crowd never closes a
    road, and "free" is not published) or that reaches beyond MAX_SEGMENTS_IN_FEATURE is dropped; among crowd runs
    that share a segment the later one counts too. The result is ordered by feature, direction and segment, has no
    segment in two runs, and joins consecutive equal segments. Raises ValueError for a run of the feed that
    tf.encode() would refuse for its segments.
    """
    values: Dict[Tuple[int, bool, int], Tuple[int, bool]] = {}
    for r in feed:
        if r.count < 1 or r.first < 0 or r.first + r.count > tf.MAX_SEGMENTS_IN_FEATURE:
            # As tf.encode() would: a broken matching is not left out without a word.
            raise ValueError(f"Segments out of range: {r}")
        for segment in range(r.first, r.first + r.count):
            values[(r.fid, r.reverse, segment)] = (r.group, False)
    from_feed = set(values)
    for r in crowd_runs:
        if r.group >= tf.G4 or r.first < 0 or r.count < 1 or r.first + r.count > tf.MAX_SEGMENTS_IN_FEATURE:
            continue
        for segment in range(r.first, r.first + r.count):
            key = (r.fid, r.reverse, segment)
            if key not in from_feed:
                values[key] = (r.group, True)
    merged: List[tf.Run] = []
    for (fid, reverse, segment), (group, crowd) in sorted(values.items()):
        last = merged[-1] if merged else None
        if (last is not None and (last.fid, last.reverse, last.group, last.crowd) == (fid, reverse, group, crowd)
                and last.first + last.count == segment):
            merged[-1] = last._replace(count=last.count + 1)
        else:
            merged.append(tf.Run(fid, segment, 1, reverse, group, crowd))
    return merged


def runs_with_crowd(feed: List[tf.Run], crowd_runs: List[tf.Run]) -> Tuple[List[tf.Run], bool]:
    """The runs of a file, and whether the crowd runs were left out: the feed's traffic is never dropped to make
    room for the crowd's within MAX_SEGMENTS. Without crowd runs the runs of the feed are as they were."""
    if not crowd_runs:
        return feed, False
    merged = merge_crowd(feed, crowd_runs)
    if sum(r.count for r in merged) > tf.MAX_SEGMENTS:
        return feed, True
    return merged, False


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
) -> Tuple[int, int]:
    """Writes <out_dir>/<map version>/<Region>.traffic, with the jams of |crowd| merged in (see merge_crowd()).
    Returns the numbers of files that changed and that failed.

    A file is replaced in one step, so a web server never sends half of it, and a file that
    did not change is left alone, so the web server keeps answering "not modified". The files say
    that they were made at |now|, by default the clock of this machine: see file_timestamp().
    """
    timestamp = file_timestamp(time.time() if now is None else now)
    changed = failed = 0
    for (version, region), matching in regions.items():
        # A region that cannot be written must not keep the others from being written.
        try:
            runs, left_out = runs_with_crowd(build_runs(matching, speeds), (crowd or {}).get((version, region), []))
            if left_out:
                log.warning("%d/%s: crowd runs left out, the file would have more than %d segments", version, region,
                            tf.MAX_SEGMENTS)
            data = tf.encode(runs, timestamp)
            version_dir = os.path.join(out_dir, str(version))
            os.makedirs(version_dir, exist_ok=True)
            changed += _write_file(os.path.join(version_dir, region + TRAFFIC_SUFFIX), data, out_dir)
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
    ):
        """|read| returns a sample, or None if the feed has nothing new, or raises. |crowd| returns the crowd runs
        to merge in at the time it is given, every cycle; nothing of the crowd without it."""
        self._regions = regions
        self._out_dir = out_dir
        self._read = read
        self._max_age_s = max_age_s
        self._clock = clock
        self._monotonic = monotonic
        self._crowd = crowd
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
        changed, failed = write_files(self._regions, speeds, self._out_dir, now, crowd)
        log.info("%d stations with a speed, %d of %d files changed", len(speeds), changed, len(self._regions))
        if not failed:
            _touch(os.path.join(self._out_dir, HEARTBEAT_FILE))

    def clear(self) -> None:
        """Writes "no traffic" for every region."""
        changed, failed = write_files(self._regions, {}, self._out_dir, self._clock())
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
