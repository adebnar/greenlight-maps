"""The publisher of a directory: writes the traffic files the app downloads, cycle after cycle, for a web server.

The runs of a file are those of runs.traffic_file(); this module reads its inputs from files and URLs (crowd_reader,
local_incident_roads, the readers of sources.py) and writes <out>/<map version>/<Region>.traffic and .incidents.
"""

import logging
import os
import tempfile
import time
from typing import Callable, Dict, Optional, Tuple

from traffic_server import crowd, incident_files, incident_roads, matcher, runs

# Touched by every cycle that left all files as they should be. The traffic files cannot tell a monitor
# that the publisher is alive: one that did not change keeps its time.
HEARTBEAT_FILE = ".heartbeat"
_TMP_PREFIX = ".tmp-"

log = logging.getLogger(__name__)


def load_regions(match_dir: str) -> runs.Regions:
    """Reads <match_dir>/<map version>/<Region>.match.json."""
    regions: runs.Regions = {}
    for version in sorted(os.listdir(match_dir)):
        version_dir = os.path.join(match_dir, version)
        if not version.isdigit() or not os.path.isdir(version_dir):
            continue
        for name in sorted(os.listdir(version_dir)):
            if name.endswith(runs.MATCH_SUFFIX):
                with open(os.path.join(version_dir, name), encoding="utf-8") as f:
                    regions[(int(version), name[: -len(runs.MATCH_SUFFIX)])] = matcher.from_json(f.read())
    return regions


def crowd_reader(path: Optional[str]) -> Callable[[float], runs.CrowdRuns]:
    """The crowd runs of the state in |path| at a time, read anew every time; none without a usable state."""

    def read(now: float) -> runs.CrowdRuns:
        if not path:
            return {}
        try:
            with open(path, "rb") as f:
                # One byte more than usable_runs() takes: a larger file is refused there, not read whole.
                data: Optional[bytes] = f.read(crowd.MAX_STATE_BYTES + 1)
        except FileNotFoundError:
            data = None
        except OSError as e:
            log.warning("Cannot read %s: %s", path, e)
            data = None
        return crowd.usable_runs(data, now)[1]

    return read


def local_incident_roads(match_dir: str) -> incident_files.RoadsOf:
    """The roads incidents are placed on, of <match_dir>/<map version>/<Region>.incident_roads.json.gz (written by
    match), read again as the serverless publisher reads its objects."""

    def read(key: Tuple[int, str]) -> Optional[bytes]:
        try:
            with open(os.path.join(match_dir, str(key[0]), key[1] + incident_roads.SUFFIX), "rb") as f:
                return f.read(incident_roads.MAX_INFLATED + 1)
        except FileNotFoundError:
            return None

    return incident_roads.Cache(read).get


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
    regions: runs.Regions,
    speeds: Dict[str, float],
    out_dir: str,
    now: Optional[float] = None,
    crowd_runs: Optional[runs.CrowdRuns] = None,
    incident_files: Optional[incident_files.Files] = None,
) -> Tuple[int, int]:
    """Writes <out_dir>/<map version>/<Region>.traffic (runs.traffic_file(), with |crowd_runs| and the closures of
    |incident_files|), and with these <Region>.incidents beside it. Returns the numbers of traffic files that changed
    and that failed; an incidents file is not counted. The stations that were estimated (runs.estimates()) are
    logged, all regions in one number.

    A file is replaced in one step, so a web server never sends half of it, and a file that
    did not change is left alone, so the web server keeps answering "not modified". The files say
    that they were made at |now|, by default the clock of this machine: see runs.file_timestamp().
    """
    timestamp = runs.file_timestamp(time.time() if now is None else now)
    changed = failed = filled = 0
    for (version, region), matching in regions.items():
        # A region that cannot be written must not keep the others from being written.
        try:
            incident = None if incident_files is None else incident_files.get((version, region))
            traffic = runs.traffic_file(matching, speeds, (crowd_runs or {}).get((version, region), []),
                                        None if incident is None else incident[0], timestamp, f"{version}/{region}")
            filled += traffic.filled_stations
            version_dir = os.path.join(out_dir, str(version))
            os.makedirs(version_dir, exist_ok=True)
            changed += _write_file(os.path.join(version_dir, region + runs.TRAFFIC_SUFFIX), traffic.data, out_dir)
            if incident is not None:
                try:
                    _write_file(os.path.join(version_dir, region + runs.INCIDENTS_SUFFIX), incident[1], out_dir)
                except OSError as e:
                    # Not a failure of the traffic.
                    log.warning("Cannot write the incidents of %d/%s: %s", version, region, type(e).__name__)
        except Exception as e:
            failed += 1
            log.error("Cannot publish %d/%s: %s", version, region, e, exc_info=not isinstance(e, (OSError, ValueError)))
    if filled:
        log.info("%d stations without a speed estimated", filled)
    return changed, failed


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


def _incident_files(read: incident_files.Feed, roads_of: incident_files.RoadsOf, regions: runs.Regions, now: float,
                    held: Optional[incident_files.FeedRead] = None) -> incident_files.Published:
    found = incident_files.publish(read, roads_of, regions, now, held)
    if found.count is not None:
        log.info("%d incidents, %d on a segment, %d closing it", found.count, found.placed, found.closing)
    return found


def publish_once(
    regions: runs.Regions,
    read: Callable[[], Optional[runs.Sample]],
    out_dir: str,
    crowd_runs: Callable[[float], runs.CrowdRuns],
    read_incidents: Optional[incident_files.Feed] = None,
    incident_roads: Optional[incident_files.RoadsOf] = None,
) -> int:
    """Publishes one sample as it is, whatever its age; the exit code. Without a sample the files stay as they are.
    The crowd state and the incidents are used only when they are recent, as in every cycle."""
    try:
        sample = read()
    except (OSError, ValueError) as e:
        log.error("No sample: %s", e)
        return 1
    if sample is None:
        log.error("No sample")
        return 1
    timestamp, speeds = sample
    log.info("Sample of %sZ: %d stations with a speed", time.strftime("%H:%M:%S", time.gmtime(timestamp)), len(speeds))
    now = time.time()
    files = None
    if read_incidents is not None and incident_roads is not None:
        files = _incident_files(read_incidents, incident_roads, regions, now).files
    changed, failed = write_files(regions, speeds, out_dir, now, crowd_runs(now), files)
    log.info("%d of %d files changed", changed, len(regions))
    return 1 if failed else 0


class Publisher:
    """Asks the feed for a sample and writes the traffic files, cycle after cycle.

    Whether the feed has stopped is judged by when a sample with a new time stamp last arrived, on
    the monotonic clock. Neither the clock of the feed nor that of this machine has to be right for that.
    """

    def __init__(
        self,
        regions: runs.Regions,
        out_dir: str,
        read: Callable[[], Optional[runs.Sample]],
        window_s: int,
        max_age_s: int,
        clock: Callable[[], float] = time.time,
        monotonic: Callable[[], float] = time.monotonic,
        crowd: Optional[Callable[[float], runs.CrowdRuns]] = None,
        read_incidents: Optional[incident_files.Feed] = None,
        incident_roads: Optional[incident_files.RoadsOf] = None,
    ):
        """|read| returns a sample, or None if the feed has nothing new, or raises. |crowd| returns the crowd runs
        to merge in at the time it is given, every cycle; nothing of the crowd without it. With |read_incidents| and
        |incident_roads| every cycle writes the incidents files too (see incident_files.publish())."""
        self._regions = regions
        self._out_dir = out_dir
        self._read = read
        self._max_age_s = max_age_s
        self._clock = clock
        self._monotonic = monotonic
        self._crowd = crowd
        self._read_incidents = read_incidents
        self._incident_roads = incident_roads
        self._held: Optional[incident_files.FeedRead] = None
        self._smoother = runs.Smoother(window_s)
        # Until the first sample, the start stands for it: a feed that never answers is stale too.
        self._news_at = monotonic()
        self._stale = False
        self._behind = False

    def _accept(self, timestamp: int, speeds: Dict[str, float]) -> None:
        now = self._clock()
        if not runs.accept_sample(self._smoother, timestamp, speeds, now, "this machine"):
            return
        self._news_at = self._monotonic()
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
        crowd_runs: runs.CrowdRuns = {}
        if self._crowd is not None:
            try:
                crowd_runs = self._crowd(now)
            except Exception:
                # The traffic of the feed is published all the same.
                log.exception("No crowd runs")
        files = None
        if self._read_incidents is not None and self._incident_roads is not None:
            found = _incident_files(self._read_incidents, self._incident_roads, self._regions, now, self._held)
            files, self._held = found.files, found.feed
        changed, failed = write_files(self._regions, speeds, self._out_dir, now, crowd_runs, files)
        log.info("%d stations with a speed, %d of %d files changed", len(speeds), changed, len(self._regions))
        if not failed:
            _touch(os.path.join(self._out_dir, HEARTBEAT_FILE))

    def clear(self) -> None:
        """Writes "no traffic" for every region, and no incidents if it publishes them."""
        now = self._clock()
        files = None if self._read_incidents is None else incident_files.empty_files(self._regions, now)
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
