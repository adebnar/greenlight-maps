"""Anonymous speed reports from phones become crowd jams when enough senders agree.

A sender is known only by a hash of its address with a salt that is replaced every day at 09:00 UTC; the address
itself is never kept. For every segment the evidence keeps the latest group of each sender; a segment is jammed
when the median of the K_SENDERS most recent senders is slower than G4.
"""

import hashlib
import json
import os
import re
import sys
from collections import OrderedDict
from typing import Callable, Dict, List, NamedTuple, Optional, Tuple

from traffic_server import traffic_format
from traffic_server.roads_index import RoadIndex
from traffic_server.traffic_format import G2, G4, G5

K_SENDERS = 3
EXPIRY_S = 900
MAX_PAST_S = 900
MAX_FUTURE_S = 300
RATE_LIMIT = 60
RATE_WINDOW_S = 300
SALT_HOUR_UTC = 9
MAX_BODY = 512
MAX_REGION_LENGTH = 64
MAX_EVIDENCE = 200_000  # segment-and-sender entries; new evidence is dropped when full
MAX_SENDERS = 50_000  # rate-limit entries
MAX_REPORT_SEGMENTS = 512  # a phone's stretch is at most 2 km of one road; longer reports are not used
MAX_SENDER_EVIDENCE = 2000  # live evidence entries of one sender; its new entries are dropped when it has them

STATE_VERSION = 1
_DAY_S = 86400
_SALT_BYTES = 16
_HASH_BYTES = 16
_KEYS = frozenset("rvfabdgt")
_REGION = re.compile(r"[A-Za-z0-9 _-]{1,%d}" % MAX_REGION_LENGTH)
_MAX_FID = (1 << 32) - 1
_MAX_MADE = 1 << 40  # seconds; far beyond any clock, and small enough for any arithmetic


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
        # (segment, sender hash) -> (arrival, effective group), in order of arrival.
        self._evidence: "OrderedDict[Tuple[_Segment, bytes], Tuple[float, int]]" = OrderedDict()
        # sender hash -> [start of its window, reports in it], in order of the start.
        self._rates: "OrderedDict[bytes, List[float]]" = OrderedDict()
        # sender hash -> its entries in _evidence; a sender without entries has no counter.
        self._sender_evidence: Dict[bytes, int] = {}

    def _check_salt(self, now: float) -> None:
        period = int((now - SALT_HOUR_UTC * 3600) // _DAY_S)
        if self._salt_period is None or period > self._salt_period:
            self._salt = self._random_bytes(_SALT_BYTES)
            self._salt_period = period
            self._evidence.clear()
            self._rates.clear()
            self._sender_evidence.clear()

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

    def _forget(self, sender: bytes) -> None:
        left = self._sender_evidence[sender] - 1
        if left:
            self._sender_evidence[sender] = left
        else:
            del self._sender_evidence[sender]

    def _expire(self, now: float) -> None:
        while self._evidence:
            arrival = next(iter(self._evidence.values()))[0]
            if now - arrival <= EXPIRY_S:
                break
            (_, sender), _ = self._evidence.popitem(last=False)
            self._forget(sender)

    def add(self, address: str, report: Report, now: float) -> int:
        """Takes a report of the address at now; 204, or 429 when the sender sent too many."""
        self._check_salt(now)
        sender = hashlib.sha256(self._salt + address.encode("utf-8")).digest()[:_HASH_BYTES]
        within = self._count(sender, now)
        if within is False:
            return 429
        if within is None or not now - MAX_PAST_S <= report.time <= now + MAX_FUTURE_S:
            return 204
        index = self._roads(report.version, report.region)
        road = index.get(report.fid) if index is not None else None
        if road is None:
            return 204
        segments, oneway, motorway = road
        if (report.last >= segments or (oneway and report.reverse)
                or report.last - report.first + 1 > MAX_REPORT_SEGMENTS):
            return 204
        group = G5 if not motorway and report.group >= G2 else report.group
        self._expire(now)
        region = sys.intern(report.region)
        for segment in range(report.first, report.last + 1):
            key = ((report.version, region, report.fid, report.reverse, segment), sender)
            if key in self._evidence:
                self._evidence.move_to_end(key)
            else:
                held = self._sender_evidence.get(sender, 0)
                if len(self._evidence) >= MAX_EVIDENCE or held >= MAX_SENDER_EVIDENCE:
                    continue  # no new entry; the sender's existing ones further on may still be refreshed
                self._sender_evidence[sender] = held + 1
            self._evidence[key] = (now, group)
        return 204

    def state(self, now: float) -> dict:
        """The jams at now, and drops the evidence older than EXPIRY_S."""
        self._check_salt(now)
        # A full pass, not _expire: after the clock went back the order of arrival is not sorted.
        for key in [key for key, (arrival, _) in self._evidence.items() if now - arrival > EXPIRY_S]:
            del self._evidence[key]
            self._forget(key[1])
        by_segment: Dict[_Segment, List[Tuple[float, bytes, int]]] = {}
        for (segment, sender), (arrival, group) in self._evidence.items():
            by_segment.setdefault(segment, []).append((arrival, sender, group))
        jams: Dict[Tuple[int, str], List[Tuple[int, bool, int, int]]] = {}
        for (version, region, fid, reverse, segment), entries in by_segment.items():
            if len(entries) < self._k:
                continue
            # The k most recent by arrival, ties broken by sender hash.
            entries.sort(key=lambda e: (-e[0], e[1]))
            value = sorted(e[2] for e in entries[: self._k])[self._k // 2]
            if value < G4:
                jams.setdefault((version, region), []).append((fid, reverse, segment, value))
        regions: Dict[str, List[List[int]]] = {}
        for (version, region), segments in sorted(jams.items()):
            rows: List[List[int]] = []
            for fid, reverse, segment, group in sorted(segments):
                last = rows[-1] if rows else None
                if (last is not None and last[0] == fid and last[3] == int(reverse) and last[4] == group
                        and last[1] + last[2] == segment):
                    last[2] += 1
                else:
                    rows.append([fid, segment, 1, int(reverse), group])
            regions[f"{version}/{region}"] = rows
        return {"version": STATE_VERSION, "made": int(now), "regions": regions}


def parse_state(data: bytes) -> Tuple[int, Dict[Tuple[int, str], List[traffic_format.Run]]]:
    """The time and the crowd runs of a state; ValueError on anything else, also on more segments than
    traffic_format.MAX_SEGMENTS in all."""
    try:
        doc = json.loads(data)
    except (ValueError, RecursionError) as e:
        raise ValueError(f"Not a crowd state: {e}") from None
    if type(doc) is not dict or doc.keys() != {"version", "made", "regions"} or doc["version"] != STATE_VERSION:
        raise ValueError("Not a crowd state of version 1")
    if type(doc["version"]) is not int or not _is_int(doc["made"], 0, _MAX_MADE) or type(doc["regions"]) is not dict:
        raise ValueError("Not a crowd state of version 1")
    result: Dict[Tuple[int, str], List[traffic_format.Run]] = {}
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
