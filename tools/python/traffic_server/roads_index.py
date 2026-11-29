"""The index of the roads of a map file that a phone may report on, and the manifest of the indexes.

The crowd-report server checks a report against it: the feature must be in the index and the segment
within the number of segments of the feature. It is built from the road export of traffic_tool and kept
next to the match files, one per map version and region. The manifest, MANIFEST_NAME, lists the (map version,
region) of every index, so that the server knows which exist without asking the store for made-up ones.
"""

import json
from typing import Dict, FrozenSet, Iterable, List, NamedTuple, Optional, Tuple

from traffic_server import matcher

INDEX_VERSION = 1
MANIFEST_VERSION = 1
MANIFEST_NAME = "roads/manifest.json"
PREFIX = "roads/"
_SUFFIX = ".reportable.json"
# Bytes per manifest entry, far more than one has: a larger manifest is refused before it is parsed.
_MANIFEST_BYTES_PER_ENTRY = 100
# The classes of the export a phone may report on, if the road is not a link: traffic::IsReportableRoad.
_CLASSES = ("motorway", "trunk")


def name(version: int, region: str) -> str:
    return f"{PREFIX}{version}/{region}{_SUFFIX}"


def pairs_of(names: Iterable[str]) -> List[Tuple[int, str]]:
    """(map version, region) of the index names among |names|, sorted."""
    pairs = []
    for n in names:
        parts = n.split("/")
        if len(parts) == 3 and parts[0] + "/" == PREFIX and parts[1].isascii() and parts[1].isdigit() \
                and parts[2].endswith(_SUFFIX) and len(parts[2]) > len(_SUFFIX):
            pairs.append((int(parts[1]), parts[2][: -len(_SUFFIX)]))
    return sorted(pairs)


def build_manifest(pairs: Iterable[Tuple[int, str]]) -> bytes:
    rows = [[version, region] for version, region in sorted(set(pairs))]
    return json.dumps({"version": MANIFEST_VERSION, "regions": rows}, separators=(",", ":")).encode("utf-8")


def parse_manifest(data: bytes, max_entries: int) -> FrozenSet[Tuple[int, str]]:
    """The (map version, region) pairs of a manifest; ValueError if it is not one, or has more than |max_entries|."""
    if len(data) > max(max_entries, 1) * _MANIFEST_BYTES_PER_ENTRY:
        raise ValueError("Not a road manifest: too large")
    try:
        doc = json.loads(data.decode("utf-8"))
        if type(doc) is not dict or doc.keys() != {"version", "regions"} or type(doc["version"]) is not int \
                or doc["version"] != MANIFEST_VERSION or type(doc["regions"]) is not list:
            raise ValueError("not a manifest of version 1")
        if len(doc["regions"]) > max_entries:
            raise ValueError(f"more than {max_entries} regions")
        pairs = set()
        for row in doc["regions"]:
            if type(row) is not list or len(row) != 2 or type(row[0]) is not int or type(row[1]) is not str:
                raise ValueError("not a region")
            pairs.add((row[0], row[1]))
    except (ValueError, UnicodeDecodeError, RecursionError) as e:
        raise ValueError(f"Not a road manifest: {e}") from None
    return frozenset(pairs)


def build(roads: List[matcher.Road]) -> bytes:
    """The index of the reportable roads, ordered by feature id so that the same roads give the same bytes."""
    rows = []
    for road in sorted(roads, key=lambda r: r.fid):
        segments = len(road.points) - 1
        if road.cls in _CLASSES and not road.link and segments >= 1:
            rows.append([road.fid, segments, int(road.oneway), int(road.cls == "motorway")])
    return json.dumps({"version": INDEX_VERSION, "roads": rows}, separators=(",", ":")).encode("utf-8")


def _int(value: object) -> int:
    if type(value) is not int:
        raise ValueError("not a number")
    return value


def _flag(value: object) -> bool:
    if type(value) is not int or value not in (0, 1):
        raise ValueError("not a flag")
    return value == 1


class RoadIndex(NamedTuple):
    # feature id -> (segments, one-way, motorway)
    roads: Dict[int, Tuple[int, bool, bool]]

    @staticmethod
    def parse(data: bytes) -> "RoadIndex":
        try:
            doc = json.loads(data.decode("utf-8"))
            if type(doc) is not dict or type(doc.get("version")) is not int or doc["version"] != INDEX_VERSION:
                raise ValueError("not an index of version 1")
            rows = doc.get("roads")
            if type(rows) is not list:
                raise ValueError("no roads")
            roads: Dict[int, Tuple[int, bool, bool]] = {}
            for row in rows:
                if type(row) is not list or len(row) != 4:
                    raise ValueError("not a road")
                fid, segments = _int(row[0]), _int(row[1])
                if fid < 0 or segments < 1:
                    raise ValueError("not a road")
                if fid in roads:
                    raise ValueError("a road is listed twice")
                roads[fid] = (segments, _flag(row[2]), _flag(row[3]))
        except (ValueError, UnicodeDecodeError, RecursionError) as e:
            raise ValueError(f"Not a road index: {e}") from None
        return RoadIndex(roads)

    def get(self, fid: int) -> Optional[Tuple[int, bool, bool]]:
        return self.roads.get(fid)
