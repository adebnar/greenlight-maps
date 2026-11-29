"""The incidents files of a publishing cycle (publish()), for both publishers: those of the feed's incidents placed by
incidents.for_regions(), or files without incidents whatever fails.
"""

import logging
from typing import Callable, Dict, Iterable, List, NamedTuple, Optional, Tuple

from traffic_server import incidents, mndot, runs
from traffic_server import incidents_format as inf
from traffic_server.incident_roads import Key, Roads

# A read of the feed that fails is made up for by the last one that did not, while that is this old at most: one
# missed read neither removes the incidents for a cycle nor opens a closed road.
HOLD_S = 300

log = logging.getLogger(__name__)

# The time of the incidents feed and its incidents: mndot.parse_incidents() of what was read.
FeedRead = Tuple[int, List[mndot.Incident]]
# Reads the feed. Raises if it cannot.
Feed = Callable[[], FeedRead]
# The roads incidents are placed on, of the regions asked for at a time, and what is wrong with them, if anything:
# incident_roads.Cache.get.
RoadsOf = Callable[[List[Key], float], Tuple[Dict[Key, Roads], Optional[str]]]
# (map version, region name) -> the incidents of the region and its file.
Files = Dict[Key, Tuple[List[inf.Entry], bytes]]


class Published(NamedTuple):
    files: Files
    # Incidents published, each counted once however many map versions have it; None if the feed or anything after
    # it failed.
    count: Optional[int]
    # The type of the exception, None without one; with a feed held over, that of the read and any problem of the
    # roads, joined by "; ".
    error: Optional[str]
    # Incidents published with a segment in a map version at least, each counted once.
    placed: int
    # Closing entries, in all map versions.
    closing: int
    # The age of the feed used instead of one that could not be read, seconds; None if none was.
    held_s: Optional[int] = None
    # What to give the next publish() as |held|: the last feed read that was not too old, None before one was.
    feed: Optional[FeedRead] = None


def empty_files(keys: Iterable[Key], now: float) -> Files:
    """Files without incidents for |keys|, dated as the traffic files."""
    empty = inf.encode([], runs.file_timestamp(now))
    return {key: ([], empty) for key in keys}


def _incident(e: inf.Entry) -> Tuple[float, float, int, str, str]:
    """What tells an incident from another: the same incident is an entry in the files of every map version."""
    return e.lat, e.lon, e.reported, e.road, e.heading


def publish(read: Feed, roads_of: RoadsOf, keys: Iterable[Key], now: float,
            held: Optional[FeedRead] = None) -> Published:
    """The incidents files of the regions |keys| at |now|, dated as the traffic files.

    Incidents are optional, and nothing of them may hurt the traffic: whatever fails (the feed cannot be read or
    parsed, its time is more than incidents.MAX_FEED_AGE_S old, the roads, the placing, the encoding) gives files
    without incidents, which say so in the summary. Never raises. A feed that cannot be read or parsed is made up for
    by |held|, the feed of an earlier call (Published.feed), while its own time is HOLD_S old at most; the summary
    tells the error and the age of what was used.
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
            if held is None or not 0 <= now - held[0] <= HOLD_S:
                raise
            feed_time, feed = held
            read_error, held_s = type(e).__name__, int(now - feed_time)
            log.warning("No incidents read: %s; those of the feed of %d s ago are used", read_error, held_s)
        incidents.check_feed_time(feed_time, now)
        held = (feed_time, feed)
        roads, problem = roads_of(keys, now)
        by_region = incidents.for_regions(feed, roads, keys)
        files = {key: (by_region[key], inf.encode(by_region[key], timestamp)) for key in keys}
        published = {_incident(e) for entries, _ in files.values() for e in entries}
        placed = {_incident(e) for entries, _ in files.values() for e in entries if e.segment is not None}
        closing = sum(e.closes for entries, _ in files.values() for e in entries)
        return Published(files, len(published), "; ".join(filter(None, (read_error, problem))) or None, len(placed),
                         closing, held_s, held)
    except Exception as e:
        # The type only, and no traceback: the text may have what the feed sent in it.
        log.warning("No incidents: %s", type(e).__name__)
        return Published(empty, None, type(e).__name__, 0, 0, None, held)
