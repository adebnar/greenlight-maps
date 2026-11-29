"""Anonymous speed reports from phones become crowd jams when enough senders agree.

A sender is known only by a hash of its address with a salt that is replaced every day at 09:00 UTC; the address
itself is never kept. The rule (docs/TRAFFIC_REPORTS.md, "When a stretch becomes a jam"):

1. Evidence (Aggregator.add): a report within the rate limit, timely and on a reportable road (_fits) gives, for
   every segment it covers, one entry per sender: when the sender was first seen there and the group of its latest
   report. A later report changes the group, not the age. Within the caps ("Caps on memory and on forged senders"):
   a report of more than MAX_REPORT_SEGMENTS segments is not used; a sender with MAX_SENDER_EVIDENCE entries gets no
   new ones; a segment with MAX_SEGMENT_SENDERS senders drops the one after the K_SENDERS newest; and a full table
   (MAX_EVIDENCE) drops the oldest entry of the sender with the most.
2. Trunk roads: on a road that is not a motorway G2 and G3 are no evidence (a wait at a red light looks like them):
   such a report is not stored and does not replace the sender's entry.
3. Lapse: an entry lapses EXPIRY_S after its sender was first seen there, however often it reports.
4. Jam (Aggregator._jam): a segment is jammed when at least K_SENDERS senders report a group slower than G4 and the
   middle group of the K_SENDERS newest senders (by first seen) is slower than G4; that group is the jam's.

A sender that repeats its report does not become newer, so a few persistent senders cannot outvote a stream of new
ones, except for about a minute every EXPIRY_S: when their entries lapse, their next reports start new ones, which
are the newest until enough new senders arrive.
"""

import hashlib
import json
import logging
import os
import re
import sys
from collections import OrderedDict
from typing import Callable, Dict, List, NamedTuple, Optional, Tuple

from traffic_server import traffic_format
from traffic_server.roads_index import RoadIndex
from traffic_server.traffic_format import G2, G3, G4, G5

K_SENDERS = 3
EXPIRY_S = 900
MAX_PAST_S = 420  # the phone rounds t down to 300 s and sends within a minute: an honest t is at most 360 s old
MAX_FUTURE_S = 300
RATE_LIMIT = 60
RATE_WINDOW_S = 300
# 09:00 UTC is the middle of the night in the Americas. Elsewhere it is not: in Europe all crowd jams would vanish
# at 10:00 or 11:00 local time, so regions outside the Americas need another hour (or a salt per region).
SALT_HOUR_UTC = 9
MAX_BODY = 512
MAX_REGION_LENGTH = 64
# The caps are about twice what a phone can reach (docs/TRAFFIC_REPORTS.md, "Caps on memory and on forged senders").
MAX_EVIDENCE = 200_000  # segment-and-sender entries; when full, the sender with the most gives up its oldest
MAX_SENDERS = 50_000  # rate-limit entries
MAX_REPORT_SEGMENTS = 350  # a phone's stretch covers at most 175 segments; longer reports are not used
MAX_SENDER_EVIDENCE = 1600  # live entries of one sender (a phone: at most 778); its new entries are dropped beyond
MAX_SEGMENT_SENDERS = 16  # live senders of a segment and direction; a new one takes the place of the K+1st newest

# The jams, written by the report server once a minute (report_server.write_state) and read by the publishers.
STATE_NAME = "crowd/state.json"
STATE_VERSION = 1
# A state older than this is of a server that stopped, and one further ahead of the publisher's clock than
# MAX_STATE_FUTURE_S is a mistake.
MAX_STATE_AGE_S = 300
MAX_STATE_FUTURE_S = 60
# Far more than the report server writes; a larger state is not read into a parser.
MAX_STATE_BYTES = 1 << 20
_DAY_S = 86400
_SALT_BYTES = 16
_HASH_BYTES = 16
_KEYS = frozenset("rvfabdgt")
_REGION = re.compile(r"[A-Za-z0-9 _-]{1,%d}" % MAX_REGION_LENGTH)
_MAX_FID = (1 << 32) - 1
_MAX_MADE = 1 << 40  # seconds; far beyond any clock, and small enough for any arithmetic
_MAX_ERROR_TEXT = 200
_TOTALS = ("taken", "used", "limited", "unknown", "unused")

log = logging.getLogger(__name__)


# (map version, region) -> the crowd runs of a state.
StateRuns = Dict[Tuple[int, str], List[traffic_format.Run]]


class Report(NamedTuple):
    region: str
    version: int
    fid: int
    first: int
    last: int
    reverse: bool
    group: int
    time: int


def _is_int(value: object, low: int, high: Optional[int] = None) -> bool:
    return type(value) is int and low <= value and (high is None or value <= high)


def _no_duplicates(pairs: List[Tuple[str, object]]) -> dict:
    doc = dict(pairs)
    if len(doc) != len(pairs):
        raise ValueError("duplicate key")
    return doc


def parse_report(body: bytes) -> Optional[Report]:
    """The report of a request body, or None if it is not exactly a valid report."""
    if len(body) > MAX_BODY:
        return None
    try:
        doc = json.loads(body.decode("utf-8"), object_pairs_hook=_no_duplicates)
    except (ValueError, RecursionError):
        return None
    if type(doc) is not dict or doc.keys() != _KEYS:
        return None
    r, v, f, a, b, d, g, t = (doc[k] for k in "rvfabdgt")
    if type(r) is not str or not _REGION.fullmatch(r):
        return None
    if not (_is_int(v, 100000, 999999) and _is_int(f, 0, _MAX_FID) and _is_int(a, 0) and _is_int(d, 0, 1)
            and _is_int(b, a, traffic_format.MAX_SEGMENTS_IN_FEATURE - 1) and _is_int(g, 0, G5) and _is_int(t, 0)):
        return None
    return Report(r, v, f, a, b, d == 1, g, t)


# (version, region, fid, reverse, segment)
_Segment = Tuple[int, str, int, bool, int]


class Aggregator:
    """The evidence of the reports and the jams it makes. Not thread-safe; the caller locks."""

    def __init__(self, roads: Callable[[int, str], Optional[RoadIndex]], k: int = K_SENDERS,
                 random_bytes: Callable[[int], bytes] = os.urandom):
        self._roads = roads
        self._k = k
        self._random_bytes = random_bytes
        self._salt = b""
        self._salt_period: Optional[int] = None
        # (segment, sender hash) -> (first seen, latest group), in order of first seen. A later report of the sender
        # changes the group only; the entry lapses EXPIRY_S after it was first seen.
        self._evidence: "OrderedDict[Tuple[_Segment, bytes], Tuple[float, int]]" = OrderedDict()
        # sender hash -> [start of its window, reports in it], in order of the start.
        self._rates: "OrderedDict[bytes, List[float]]" = OrderedDict()
        # sender hash -> the segments of its entries in _evidence, in order of first seen; none without entries.
        self._sender_evidence: Dict[bytes, List[_Segment]] = {}
        # number of entries -> the senders that have that many, in order of reaching it, and the largest number.
        self._by_count: Dict[int, Dict[bytes, None]] = {}
        self._most = 0
        # segment -> its senders in _evidence, in order of first seen; at most MAX_SEGMENT_SENDERS.
        self._segment_senders: Dict[_Segment, List[bytes]] = {}
        # Reports since the last take_totals(), by what became of them: numbers only.
        self._totals = dict.fromkeys(_TOTALS, 0)

    def take_totals(self) -> Dict[str, int]:
        """The reports since the last call (taken; used, answered 429, for an unknown region or map version, unused
        otherwise) and the evidence entries, the senders with evidence and the rate-counted senders now."""
        totals = dict(self._totals, entries=len(self._evidence), senders=len(self._sender_evidence),
                      rate_counted=len(self._rates))
        self._totals = dict.fromkeys(_TOTALS, 0)
        return totals

    def _check_salt(self, now: float) -> None:
        period = int((now - SALT_HOUR_UTC * 3600) // _DAY_S)
        if self._salt_period is None or period > self._salt_period:
            self._salt = self._random_bytes(_SALT_BYTES)
            self._salt_period = period
            self._evidence.clear()
            self._rates.clear()
            self._sender_evidence.clear()
            self._segment_senders.clear()
            self._by_count.clear()
            self._most = 0

    def _count(self, sender: bytes, now: float) -> Optional[bool]:
        """Counts a report of the sender in a fixed window from its first one: whether it is within the limit, or
        None if there is no room to count a new sender."""
        while self._rates:
            start = next(iter(self._rates.values()))[0]
            if 0 <= now - start < RATE_WINDOW_S:
                break
            self._rates.popitem(last=False)
        entry = self._rates.get(sender)
        if entry is not None and not 0 <= now - entry[0] < RATE_WINDOW_S:  # possible only if the clock went back
            del self._rates[sender]
            entry = None
        if entry is None:
            if len(self._rates) >= MAX_SENDERS:
                return None
            entry = self._rates[sender] = [now, 0]
        entry[1] += 1
        return entry[1] <= RATE_LIMIT

    def _recount(self, sender: bytes, before: int, after: int) -> None:
        """Moves |sender| from the senders with |before| entries to those with |after|; O(1), and O(1) amortised for
        _most, which moves by one with every change of one count."""
        if before:
            senders = self._by_count[before]
            del senders[sender]
            if not senders:
                del self._by_count[before]
        if after:
            self._by_count.setdefault(after, {})[sender] = None
        self._most = max(self._most, after)
        while self._most and self._most not in self._by_count:
            self._most -= 1

    def _remove(self, key: Tuple[_Segment, bytes]) -> None:
        """Removes an entry of _evidence and its counts."""
        del self._evidence[key]
        segment, sender = key
        senders = self._segment_senders[segment]
        senders.remove(sender)
        if not senders:
            del self._segment_senders[segment]
        held = self._sender_evidence[sender]
        held.remove(segment)  # O(entries of the sender), at most MAX_SENDER_EVIDENCE; usually the first
        if not held:
            del self._sender_evidence[sender]
        self._recount(sender, len(held) + 1, len(held))

    def _make_room(self) -> None:
        """A full table gives up the oldest entry of the sender with the most entries, of those the last to reach that
        many: so a sender with k entries loses one only when all others have fewer (docs/TRAFFIC_REPORTS.md, "Known
        limits"), and a flood at the most churns its own entries. O(1) but for _remove."""
        sender = next(reversed(self._by_count[self._most]))
        self._remove((self._sender_evidence[sender][0], sender))

    def _expire(self, now: float) -> None:
        while self._evidence:
            key, (arrival, _) = next(iter(self._evidence.items()))
            if now - arrival <= EXPIRY_S:
                break
            self._remove(key)

    def add(self, address: str, report: Report, now: float) -> int:
        """Takes a report of the address at now; 204, or 429 when the sender sent too many."""
        self._check_salt(now)
        self._totals["taken"] += 1
        status, outcome = self._add(address, report, now)
        self._totals[outcome] += 1
        return status

    def _add(self, address: str, report: Report, now: float) -> Tuple[int, str]:
        sender = hashlib.sha256(self._salt + address.encode("utf-8")).digest()[:_HASH_BYTES]
        within = self._count(sender, now)
        if within is False:
            return 429, "limited"
        if within is None or not now - MAX_PAST_S <= report.time <= now + MAX_FUTURE_S:
            return 204, "unused"
        index = self._roads(report.version, report.region)
        if index is None:
            return 204, "unknown"
        road = index.get(report.fid)
        if road is None or not _fits(report, *road):
            return 204, "unused"
        self._record(sender, report, now)
        return 204, "used"

    def _record(self, sender: bytes, report: Report, now: float) -> None:
        """Rules 1 and 3: the sender's entry on every segment of the report, new or with the report's group."""
        self._expire(now)
        region = sys.intern(report.region)
        for segment in range(report.first, report.last + 1):
            key = ((report.version, region, report.fid, report.reverse, segment), sender)
            entry = self._evidence.get(key)
            if entry is not None and now - entry[0] > EXPIRY_S:  # possible only if the clock went back
                self._remove(key)
                entry = None
            if entry is not None:
                # The value only: the entry keeps its place in the order and its lifetime.
                self._evidence[key] = (entry[0], report.group)
                continue
            held = self._sender_evidence.get(sender)
            if held is not None and len(held) >= MAX_SENDER_EVIDENCE:
                continue  # no new entry; the sender's existing ones further on may still be updated
            senders = self._segment_senders.get(key[0])
            if senders is not None and len(senders) >= MAX_SEGMENT_SENDERS:
                # Rule 4 looks at the K newest only, so the one after them gives way: not the oldest, which would
                # come back as the newest at its next report, as a sender whose entry lapsed does.
                self._remove((key[0], senders[-self._k - 1]))
            if len(self._evidence) >= MAX_EVIDENCE:
                # Rather than refuse everybody's new evidence until the oldest lapses.
                self._make_room()
            held = self._sender_evidence.setdefault(sender, [])
            held.append(key[0])
            self._recount(sender, len(held) - 1, len(held))
            self._segment_senders.setdefault(key[0], []).append(sender)
            self._evidence[key] = (now, report.group)

    def _jam(self, entries: List[Tuple[float, int, bytes]]) -> Optional[int]:
        """Rule 4: the group of the jam of a segment with these (first seen, group, sender), or None."""
        if sum(1 for e in entries if e[1] < G4) < self._k:
            return None
        # The k newest by first seen, ties broken by sender hash.
        newest = sorted(entries, key=lambda e: (-e[0], e[2]))[: self._k]
        group = sorted(e[1] for e in newest)[self._k // 2]
        return group if group < G4 else None

    def state(self, now: float) -> dict:
        """The jams at now, and drops the evidence older than EXPIRY_S."""
        self._check_salt(now)
        # A full pass, not _expire: after the clock went back the order of arrival is not sorted.
        for key in [key for key, (arrival, _) in self._evidence.items() if now - arrival > EXPIRY_S]:
            self._remove(key)
        jams: Dict[Tuple[int, str], List[Tuple[int, bool, int, int]]] = {}
        for key, senders in self._segment_senders.items():
            version, region, fid, reverse, segment = key
            group = self._jam([(*self._evidence[(key, sender)], sender) for sender in senders])
            if group is not None:
                jams.setdefault((version, region), []).append((fid, reverse, segment, group))
        regions = {f"{version}/{region}": _rows(segments) for (version, region), segments in sorted(jams.items())}
        return {"version": STATE_VERSION, "made": int(now), "regions": regions}


def _fits(report: Report, segments: int, oneway: bool, motorway: bool) -> bool:
    """Whether the report is evidence on its road: within its segments and directions, not longer than
    MAX_REPORT_SEGMENTS, and (rule 2) not G2 or G3 on a road that is not a motorway."""
    return (report.last < segments and not (oneway and report.reverse)
            and report.last - report.first + 1 <= MAX_REPORT_SEGMENTS
            and (motorway or not G2 <= report.group <= G3))


def _rows(segments: List[Tuple[int, bool, int, int]]) -> List[List[int]]:
    """The rows of the state, [fid, first, count, reverse, group], of jammed (fid, reverse, segment, group)."""
    rows: List[List[int]] = []
    for fid, reverse, segment, group in sorted(segments):
        last = rows[-1] if rows else None
        if last is not None and last[0] == fid and last[3] == int(reverse) and last[4] == group \
                and last[1] + last[2] == segment:
            last[2] += 1
        else:
            rows.append([fid, segment, 1, int(reverse), group])
    return rows


def parse_state(data: bytes) -> Tuple[int, StateRuns]:
    """The time and the crowd runs of a state; ValueError on anything else, also on more segments than
    traffic_format.MAX_SEGMENTS in all. The text of the error is at most _MAX_ERROR_TEXT characters: it goes to
    the publisher's log, and a state can have a megabyte in one row."""
    try:
        return _parse_state(data)
    except ValueError as e:
        raise ValueError(str(e)[:_MAX_ERROR_TEXT]) from None


def _parse_state(data: bytes) -> Tuple[int, StateRuns]:
    try:
        doc = json.loads(data)
    except (ValueError, RecursionError) as e:
        raise ValueError(f"Not a crowd state: {e}") from None
    if (type(doc) is not dict or doc.keys() != {"version", "made", "regions"} or type(doc["version"]) is not int
            or doc["version"] != STATE_VERSION or not _is_int(doc["made"], 0, _MAX_MADE)
            or type(doc["regions"]) is not dict):
        raise ValueError("Not a crowd state of version 1")
    result: StateRuns = {}
    # The publisher merges the runs into traffic files: together not more than one file can have.
    segments = 0
    for name, rows in doc["regions"].items():
        version, _, region = name.partition("/")
        if not version.isascii() or not version.isdigit() or not _REGION.fullmatch(region):
            raise ValueError(f"Not a region: {name!r}")
        if type(rows) is not list:
            raise ValueError(f"Not runs: {name!r}")
        runs = []
        for row in rows:
            if type(row) is not list or len(row) != 5:
                raise ValueError(f"Not a run: {row!r}")
            fid, first, count, reverse, group = row
            if not (_is_int(fid, 0, _MAX_FID) and _is_int(first, 0) and _is_int(count, 1) and _is_int(reverse, 0, 1)
                    and _is_int(group, 0, G5) and first + count <= traffic_format.MAX_SEGMENTS_IN_FEATURE):
                raise ValueError(f"Not a run: {row!r}")
            segments += count
            if segments > traffic_format.MAX_SEGMENTS:
                raise ValueError(f"More than {traffic_format.MAX_SEGMENTS} segments")
            runs.append(traffic_format.Run(fid, first, count, reverse == 1, group, True))
        result[(int(version), region)] = runs
    return doc["made"], result


def usable_runs(data: Optional[bytes], now: float) -> Tuple[Optional[int], StateRuns]:
    """The age in seconds and the runs of a state |data| at |now|, for a publisher; (None, {}) for no state, or one
    that cannot be used: larger than MAX_STATE_BYTES, not a state, older than MAX_STATE_AGE_S, or more than
    MAX_STATE_FUTURE_S ahead of the clock. Never raises: the state is not to be trusted, and the feed is published
    without it.
    """
    if data is None:
        return None, {}
    try:
        if len(data) > MAX_STATE_BYTES:
            log.warning("The crowd state has more than %d bytes: no crowd jams", MAX_STATE_BYTES)
            return None, {}
        made, runs = parse_state(data)
        # In integers: parse_state() bounds |made|, but a float of a large one would not be exact.
        age = int(now) - made
        if age > MAX_STATE_AGE_S:
            log.warning("The crowd state is %d s old: no crowd jams", age)
            return None, {}
        if age < -MAX_STATE_FUTURE_S:
            log.warning("The crowd state is %d s ahead of the clock: no crowd jams", -age)
            return None, {}
        return age, runs
    except ValueError as e:
        log.warning("Cannot use the crowd state: %s", f"{type(e).__name__}: {e}"[:_MAX_ERROR_TEXT])
    except Exception as e:
        log.error("Cannot use the crowd state: %s", type(e).__name__, exc_info=True)
    return None, {}
