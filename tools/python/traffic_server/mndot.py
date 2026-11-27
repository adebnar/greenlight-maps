"""The open traffic data of the Minnesota Department of Transportation (IRIS).

https://data.dot.state.mn.us/iris_xml/
  metro_config.xml.gz  the roads as corridors of nodes, some of them detector stations; changes daily
  stat_sample.xml.gz   the speed at every station, every 30 seconds
"""

import calendar
import datetime
import math
import xml.etree.ElementTree as ET
from typing import BinaryIO, Dict, List, NamedTuple, Optional, Tuple

BASE_URL = "https://data.dot.state.mn.us/iris_xml/"
CONFIG_FILE = "metro_config.xml.gz"
SAMPLES_FILE = "stat_sample.xml.gz"

_MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]
_UTC_OFFSET_H = {"CST": -6, "CDT": -5}
# A year outside of these is a broken time stamp, whatever else it says.
_MIN_YEAR, _MAX_YEAR = 2000, 2199


class Node(NamedTuple):
    name: str
    # Station (a detector station or a point that only gives the corridor its shape), Entrance, Exit, ...
    node_type: str
    station_id: Optional[str]
    lat: float
    lon: float
    limit_mph: float
    active: bool


class Corridor(NamedTuple):
    """One direction of a road. The nodes are in the order of travel."""

    route: str
    direction: str
    nodes: List[Node]


def _parse(f: BinaryIO, root_tag: str) -> ET.Element:
    try:
        root = ET.parse(f).getroot()
    except (ET.ParseError, UnicodeError, ValueError) as e:
        raise ValueError(f"Not XML: {e}") from e
    if root.tag != root_tag:
        raise ValueError(f"Expected <{root_tag}>, got <{root.tag}>")
    return root


def _float(s: Optional[str]) -> Optional[float]:
    try:
        value = float(s)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None
    return value if math.isfinite(value) else None


def parse_config(f: BinaryIO) -> List[Corridor]:
    """Reads metro_config.xml. Nodes without coordinates and corridors without nodes are left out."""
    corridors = []
    for c in _parse(f, "tms_config").iter("corridor"):
        nodes = []
        for n in c.iter("r_node"):
            lat, lon = _float(n.get("lat")), _float(n.get("lon"))
            if lat is None or lon is None or abs(lat) > 90 or abs(lon) > 180:
                continue
            limit = _float(n.get("s_limit", "55"))
            nodes.append(
                Node(
                    n.get("name", ""),
                    n.get("n_type", "Station"),
                    n.get("station_id") or None,
                    lat,
                    lon,
                    limit if limit is not None and limit > 0 else 0.0,
                    n.get("active", "t") == "t",
                )
            )
        if nodes:
            corridors.append(Corridor(c.get("route", ""), c.get("dir", ""), nodes))
    return corridors


def parse_timestamp(s: str) -> int:
    """'Fri Nov 27 13:04:30 CST 2026' as seconds since the epoch."""
    try:
        _, month, day, clock, zone, year = s.split()
        h, m, sec = (int(x) for x in clock.split(":"))
        if not _MIN_YEAR <= int(year) <= _MAX_YEAR:
            raise ValueError(f"year {year}")
        # datetime checks the ranges; calendar.timegm alone takes day 99 for a day of a later month.
        t = datetime.datetime(int(year), _MONTHS.index(month) + 1, int(day), h, m, sec)
        return calendar.timegm(t.timetuple()) - _UTC_OFFSET_H[zone] * 3600
    except (ValueError, KeyError, OverflowError) as e:
        raise ValueError(f"Not a time stamp of the feed: {s!r}") from e


def parse_samples(f: BinaryIO) -> Tuple[int, int, Dict[str, float]]:
    """Reads stat_sample.xml: the time of the sample, its period in seconds and the speed in mph by station.

    Stations without a speed (no vehicles in the period, or a failed detector) are left out.
    """
    root = _parse(f, "traffic_sample")
    timestamp = parse_timestamp(root.get("time_stamp", ""))
    try:
        period = int(root.get("period", ""))
    except ValueError as e:
        raise ValueError("No period in the samples") from e
    speeds = {}
    for s in root.iter("sample"):
        speed = _float(s.get("speed"))
        sensor = s.get("sensor")
        if sensor and speed is not None and speed >= 0:
            speeds[sensor] = speed
    return timestamp, period, speeds
