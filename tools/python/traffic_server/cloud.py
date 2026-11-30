"""The publisher without a server: one cycle per call, and everything it has to remember in a bucket.

A scheduler calls it once a minute. Between two calls there may be no process at all, so what
Publisher keeps in memory is here an object of the private store:

  private store   match/<map version>/<Region>.match.json   the output of match, uploaded by hand
                  state/samples.json                        the last samples, written by every cycle
                  crowd/state.json                          the crowd jams, written by the report server
                  roads/<map version>/<Region>.incident_roads.json.gz
                                                            the roads incidents are placed on, by rematch
  public store    <map version>/<Region>.traffic            what the app downloads
                  <map version>/<Region>.incidents          the incidents, with an incidents feed

One call at a time: two cycles at once would overwrite each other's state.
"""

import hashlib
import json
import logging
import math
from typing import Callable, Dict, List, Optional, Tuple

from traffic_server import crowd, incident_files, incident_roads, matcher, runs
from traffic_server.storage import Store

STATE_NAME = "state/samples.json"
STATE_VERSION = 1

# A warm instance asks for the match files this often: a new one needs no new deployment.
REGIONS_TTL_S = 600

TRAFFIC_CONTENT_TYPE = "application/octet-stream"
# Every request of the app asks the bucket, which answers "not modified" for a file that did not change.
# Without this a public object is cached for an hour, by whoever is on the way.
TRAFFIC_CACHE_CONTROL = "no-cache, max-age=0"

_MAX_ERROR_TEXT = 200

log = logging.getLogger(__name__)


class Memory:
    """What an instance knows from its last call. Nothing here is needed: a new instance starts without."""

    def __init__(self) -> None:
        self.regions: runs.Regions = {}
        # The match files that could not be read, as texts for the summary.
        self.region_errors: List[str] = []
        # When the regions were last read, all of them; None to read them at the next call.
        self.regions_at: Optional[float] = None
        self.has_regions = False
        # The last state could not be saved: the one in the store does not know what was written since.
        self.state_lost = False
        # The roads incidents are placed on, read from the private store the first time they are needed.
        self.incident_roads: Optional[incident_roads.Cache] = None
        # The last incidents feed that was read, for a read that fails (incident_files.Published.feed).
        self.incidents_feed: Optional[incident_files.FeedRead] = None


_MEMORY = Memory()


class State:
    """The object STATE_NAME."""

    def __init__(self) -> None:
        # Time stamp of the feed -> speed in mph by station; what Smoother holds.
        self.samples: Dict[int, Dict[str, float]] = {}
        # The time of the server when a sample with a new time stamp was last accepted.
        self.accepted_at: Optional[float] = None
        # Object name -> SHA-256 of the bytes last written to the public store.
        self.hashes: Dict[str, str] = {}


def _short(e: BaseException) -> str:
    return f"{type(e).__name__}: {e}"[:_MAX_ERROR_TEXT]


def _region_of(name: str) -> Optional[Tuple[int, str]]:
    """(map version, region) of match/<map version>/<Region>.match.json, None for any other name."""
    parts = name.split("/")
    if len(parts) != 3 or parts[0] + "/" != runs.MATCH_PREFIX or not parts[1].isdigit():
        return None
    region = parts[2][: -len(runs.MATCH_SUFFIX)]
    if not parts[2].endswith(runs.MATCH_SUFFIX) or not region:
        return None
    return int(parts[1]), region


def _read_regions(memory: Memory, store: Store) -> None:
    """Like publisher.load_regions(), but a file that cannot be read does not stop the others."""
    regions: runs.Regions = {}
    errors: List[str] = []
    for name in sorted(store.list(runs.MATCH_PREFIX)):
        key = _region_of(name)
        if key is None:
            continue
        try:
            data = store.read(name)
            if data is None:
                # Removed since the listing.
                continue
            regions[key] = matcher.from_json(data.decode("utf-8"))
        except (OSError, ValueError, LookupError, TypeError, AttributeError, ArithmeticError) as e:
            log.error("Cannot read %s: %s", name, e)
            errors.append(f"{name}: {_short(e)}")
            # Better the roads of yesterday than none.
            if key in memory.regions:
                regions[key] = memory.regions[key]
    if not regions and not errors:
        log.error("No %s<map version>/<Region>%s in the private store", runs.MATCH_PREFIX, runs.MATCH_SUFFIX)
        errors.append("No match files")
    memory.regions, memory.region_errors = regions, errors
    log.info("%d regions: %s", len(regions), ", ".join(f"{v}/{r}" for v, r in regions))


def _regions(memory: Memory, store: Store, now: float) -> runs.Regions:
    if memory.regions_at is None or not 0 <= now - memory.regions_at < REGIONS_TTL_S:
        try:
            _read_regions(memory, store)
        except OSError as e:
            if not memory.has_regions:
                raise
            log.warning("Keeping the regions of the last time: %s", e)
        else:
            memory.has_regions = True
            # With a file that could not be read, they are asked for again at the next call.
            memory.regions_at = None if memory.region_errors else now
    return memory.regions


def _parse_state(data: bytes, now: float) -> State:
    """Raises for anything that save_state() did not write."""
    raw = json.loads(data)
    if not isinstance(raw, dict) or raw.get("version") != STATE_VERSION:
        raise ValueError(f"not a state of version {STATE_VERSION}")
    state = State()
    for stamp, speeds in raw["samples"].items():
        for station, speed in speeds.items():
            if isinstance(speed, bool) or not isinstance(speed, (int, float)) or not math.isfinite(speed):
                raise ValueError(f"not a speed: {speed!r}")
        state.samples[int(stamp)] = {station: float(speed) for station, speed in speeds.items()}
    accepted_at = raw["accepted_at"]
    if accepted_at is not None:
        if isinstance(accepted_at, bool) or not isinstance(accepted_at, (int, float)) or not math.isfinite(accepted_at):
            raise ValueError(f"not a time: {accepted_at!r}")
        # A time ahead of the clock would keep the samples from ever getting old.
        state.accepted_at = min(accepted_at, now)
    for name, digest in raw["hashes"].items():
        if not isinstance(digest, str):
            raise ValueError(f"not a hash: {digest!r}")
        state.hashes[name] = digest

    # Never written by a cycle, see _accept(). With such a sample every one of the feed would be too old.
    ahead = [t for t in state.samples if t > now + runs.MAX_AHEAD_S]
    if ahead:
        log.warning("State: %d samples ahead of the clock dropped", len(ahead))
        for t in ahead:
            del state.samples[t]
    return state


def load_state(store: Store, now: float) -> State:
    """Whatever is wrong with the state, the cycle goes on without: it writes every file and a new state."""
    try:
        data = store.read(STATE_NAME)
        if data is None:
            log.info("No %s: a fresh start", STATE_NAME)
            return State()
        return _parse_state(data, now)
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as e:
        log.warning("Cannot use %s, a fresh start: %s", STATE_NAME, _short(e))
        return State()


def save_state(store: Store, state: State) -> None:
    data = json.dumps(
        {
            "version": STATE_VERSION,
            "accepted_at": state.accepted_at,
            "samples": {str(t): state.samples[t] for t in sorted(state.samples)},
            "hashes": state.hashes,
        },
        separators=(",", ":"),
    )
    # Nobody but the next cycle reads it.
    store.write(STATE_NAME, data.encode(), "application/json", "no-store")


def load_crowd(store: Store, now: float) -> Tuple[Optional[int], runs.CrowdRuns]:
    """crowd.usable_runs() of crowd.STATE_NAME. Nothing of it is a failure of the cycle: the feed is published
    without."""
    try:
        data = store.read(crowd.STATE_NAME)
    except Exception as e:
        log.warning("Cannot read %s: %s", crowd.STATE_NAME, _short(e))
        return None, {}
    if data is None:
        log.info("No %s: no crowd jams", crowd.STATE_NAME)
    return crowd.usable_runs(data, now)


def _write_files(
    regions: runs.Regions,
    speeds: Dict[str, float],
    store: Store,
    hashes: Dict[str, str],
    errors: List[str],
    now: float,
    crowd_jams: Optional[runs.CrowdRuns] = None,
    incident_files: Optional[incident_files.Files] = None,
) -> Tuple[Dict[str, str], int, int, int, int, Optional[str]]:
    """Writes the files of runs.traffic_file() that are not what |hashes| says, with |crowd_jams| and the closures
    and incidents files of |incident_files|. Returns the hashes of what the store has now, the numbers of traffic
    files that changed and that failed, the number of crowd runs in the files, the number of stations estimated
    in them, and the type of the first error of an incidents file.
    """
    written: Dict[str, str] = {}
    changed = failed = merged = filled = 0
    incidents_error: Optional[str] = None
    # In steps: traffic that does not change is written again once per step, not once per cycle.
    timestamp = runs.file_timestamp(now)

    def put(name: str, data: bytes) -> bool:
        """Writes |data| unless the store has it; whether it wrote. Without a hash until it is written: after a
        failure nobody knows what the store has."""
        digest = hashlib.sha256(data).hexdigest()
        wrote = hashes.get(name) != digest
        if wrote:
            store.write(name, data, TRAFFIC_CONTENT_TYPE, TRAFFIC_CACHE_CONTROL)
        written[name] = digest
        return wrote

    for (version, region), matching in regions.items():
        name = f"{version}/{region}{runs.TRAFFIC_SUFFIX}"
        # A region that cannot be written must not keep the others from being written.
        try:
            incident = None if incident_files is None else incident_files.get((version, region))
            traffic = runs.traffic_file(matching, speeds, (crowd_jams or {}).get((version, region), []),
                                        None if incident is None else incident[0], timestamp, name)
            if traffic.crowd_problem:
                # Not a failure: the file has the feed's traffic.
                errors.append(f"{name}: {traffic.crowd_problem}")
            incidents_error = incidents_error or traffic.closure_problem
            changed += put(name, traffic.data)
            merged += sum(r.crowd for r in traffic.runs)
            filled += traffic.filled_stations
            if incident is not None:
                incidents_name = f"{version}/{region}{runs.INCIDENTS_SUFFIX}"
                try:
                    put(incidents_name, incident[1])
                except OSError as e:
                    # Not a failure of the traffic.
                    log.warning("Cannot publish %s: %s", incidents_name, type(e).__name__)
                    errors.append(f"{incidents_name}: {_short(e)}")
                    incidents_error = incidents_error or type(e).__name__
        except Exception as e:
            failed += 1
            errors.append(f"{name}: {_short(e)}")
            log.error("Cannot publish %s: %s", name, e, exc_info=not isinstance(e, (OSError, ValueError)))
    return written, changed, failed, merged, filled, incidents_error


def run_once(
    public_store: Store,
    private_store: Store,
    read_feed: Callable[[], Optional[runs.Sample]],
    now: float,
    window_s: int = 90,
    max_age_s: int = 300,
    memory: Optional[Memory] = None,
    read_incidents: Optional[incident_files.Feed] = None,
) -> dict:
    """One cycle of the publisher: reads the feed, writes the traffic files that changed, saves the state.

    |read_feed| returns a sample, or None if the feed has nothing new, or raises. |now| is the time of
    the server, which here is trusted: with no process that lives from one sample to the next there is
    no monotonic clock to go by. The crowd jams of crowd.STATE_NAME are merged in, also when the feed is
    stale. With |read_incidents| it writes the incidents files too, see incident_files.publish(): the roads are
    those of incident_roads.name() in the private store. Returns a summary for the log; "ok" is false if a traffic
    file, the state or a match file failed, never for the crowd state or the incidents. Raises if there are no
    regions to publish for, because the store cannot be read.
    """
    memory = memory or _MEMORY
    regions = _regions(memory, private_store, now)
    errors = list(memory.region_errors)
    ok = not errors

    state = load_state(private_store, now)
    smoother = runs.Smoother(window_s)
    for t in sorted(state.samples):
        smoother.add(t, state.samples[t])

    accepted = False
    try:
        sample = read_feed()
        if sample is not None:
            accepted = runs.accept_sample(smoother, sample[0], sample[1], now, "the server")
    except (OSError, ValueError) as e:
        # The last samples stay in use until they are too old.
        log.warning("No new sample: %s", e)
        errors.append(f"Feed: {_short(e)}")
    except Exception as e:
        # Not a reason to skip the writing below: it is what empties the files of a feed that stopped.
        log.exception("No new sample")
        errors.append(f"Feed: {_short(e)}")
    if accepted:
        state.accepted_at = now

    # No speeds at all if the feed has stopped: old traffic is worse than no traffic.
    latest = smoother.latest
    stale = latest is None or state.accepted_at is None or now - state.accepted_at > max_age_s
    if stale and state.accepted_at is not None:
        log.warning("No new sample from the feed for more than %d s: publishing no traffic", max_age_s)
    speeds = {} if stale else smoother.speeds(latest)

    crowd_age, crowd_jams = load_crowd(private_store, now)
    found: Optional[incident_files.Published] = None
    if read_incidents is not None:
        if memory.incident_roads is None:
            memory.incident_roads = incident_roads.Cache(
                lambda key: private_store.read(incident_roads.name(*key)), REGIONS_TTL_S)
        found = incident_files.publish(read_incidents, memory.incident_roads.get, regions, now, memory.incidents_feed)
        memory.incidents_feed = found.feed
    hashes = {} if memory.state_lost else state.hashes
    state.hashes, changed, failed, merged, filled, incidents_error = _write_files(
        regions, speeds, public_store, hashes, errors, now, crowd_jams, None if found is None else found.files)
    state.samples = smoother.samples

    # Last, so that it never says more than was done.
    try:
        save_state(private_store, state)
        memory.state_lost = False
    except Exception as e:
        memory.state_lost = True
        errors.append(f"{STATE_NAME}: {_short(e)}")
        log.error("Cannot save %s: %s", STATE_NAME, e, exc_info=not isinstance(e, (OSError, ValueError)))

    summary = {
        "ok": ok and not failed and not memory.state_lost,
        "sample_time": latest,
        "accepted": accepted,
        "stations": len(speeds),
        "stale": stale,
        "regions": len(regions),
        "changed": changed,
        "failed": failed,
        "state_saved": not memory.state_lost,
        "errors": errors,
        # Seconds, None without a state that could be used; and the crowd runs in the files.
        "crowd_age": crowd_age,
        "crowd_runs": merged,
        # The stations without a speed that have an estimate from their neighbours in the files, of all regions.
        "filled_stations": filled,
    }
    if found is not None:
        # The number of incidents, None if there were none to be had; the type of what went wrong, if anything did.
        summary["incidents"] = found.count
        summary["incidents_error"] = "; ".join(filter(None, (found.error, incidents_error))) or None
        summary["incidents_placed"] = found.placed
        summary["incidents_closing"] = found.closing
        # Seconds: the age of the feed used because the feed could not be read; None if it could.
        summary["incidents_held_s"] = found.held_s
    return summary
