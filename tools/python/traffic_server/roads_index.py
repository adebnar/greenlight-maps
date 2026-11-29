"""The index of the roads of a map file that a phone may report on.

The crowd-report server checks a report against it: the feature must be in the index and the segment
within the number of segments of the feature. It is built from the road export of traffic_tool and kept
next to the match files, one per map version and region.
"""

import json
from typing import Dict, List, NamedTuple, Optional, Tuple

from traffic_server import matcher

INDEX_VERSION = 1
# The classes of the export a phone may report on, if the road is not a link: traffic::IsReportableRoad.
_CLASSES = ("motorway", "trunk")


def name(version: int, region: str) -> str:
    return f"roads/{version}/{region}.reportable.json"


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
