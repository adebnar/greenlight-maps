"""The open traffic data of the Minnesota Department of Transportation (IRIS).

https://data.dot.state.mn.us/iris_xml/
  metro_config.xml.gz  the roads as corridors of nodes, some of them detector stations; changes daily
  stat_sample.xml.gz   the speed at every station, every 30 seconds
  incident.xml.gz      the active incidents (crashes, stalls, roadwork, hazards), every 30 seconds
"""

import calendar
import datetime
import math
import xml.etree.ElementTree as ET
from xml.parsers import expat
from typing import BinaryIO, Dict, List, NamedTuple, Optional, Tuple

BASE_URL = "https://data.dot.state.mn.us/iris_xml/"
CONFIG_FILE = "metro_config.xml.gz"
SAMPLES_FILE = "stat_sample.xml.gz"
INCIDENTS_FILE = "incident.xml.gz"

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

_INCIDENT_KINDS = {"INCIDENT_CRASH": 0, "INCIDENT_STALL": 1, "INCIDENT_ROADWORK": 2, "INCIDENT_HAZARD": 3}
# The characters of the |impact| attribute, one per lane with a shoulder on each side, from IRIS,
# src/us/mn/state/dot/tms/LaneImpact.java (github.com/mnit-rtmc/iris): FREE_FLOWING '.', AFFECTED '?',
# BLOCKED '!'. LaneImpact.fromString takes any other character as free flowing, and LaneImpact.fromLanes
# makes n_lanes + 2 characters, which is where the shoulders come from. The first character is the left
# side: src/us/mn/state/dot/tms/client/incident/ImpactPanel.java keeps an "Array of lane impact panels from
# left to right", and LaneImpact.fromArray writes the string in the order of that array; sql/tms-template.sql,
# incident_blocked_lanes, strips the first and the last character as the shoulders.
_LANE_IMPACT = {".": 0, "?": 1, "!": 2}


class Incident(NamedTuple):
    name: str
    # 0 crash, 1 stall, 2 roadwork, 3 hazard
    kind: int
    # Seconds since the epoch.
    reported: int
    detail: str
    # "Mainline", ramps, ...
    lane_code: str
    road: str
    # NB, SB, EB or WB
    heading: str
    # The cross street.
    location: str
    lat: float
    lon: float
    # The travel lanes from the left, without the shoulders: 0 open, 1 partly blocked, 2 blocked.
    lanes: Tuple[int, ...]
    confirmed: bool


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
    # By expat's events, without a tree: a tree of a large document of small elements costs many times its size.
    # The same parser as ElementTree's (the same limits on entities), and its names: "{uri}local" with a namespace.
    parser = expat.ParserCreate(namespace_separator="}")
    root: List[Tuple[str, Dict[str, str]]] = []
    speeds = {}

    def start(name: str, attributes: Dict[str, str]) -> None:
        if "}" in name:
            name = "{" + name
        if not root:
            root.append((name, attributes))
        elif name == "sample":
            speed = _float(attributes.get("speed"))
            sensor = attributes.get("sensor")
            if sensor and speed is not None and speed >= 0:
                speeds[sensor] = speed

    parser.StartElementHandler = start
    # Without a handler expat skips a reference to an external entity in content; ElementTree refused it. A handler
    # that returns 0 makes it an error again (nothing is read either way).
    parser.ExternalEntityRefHandler = lambda *_: 0
    try:
        parser.ParseFile(f)
    except (expat.ExpatError, UnicodeError, ValueError) as e:
        raise ValueError(f"Not XML: {e}") from e
    if root[0][0] != "traffic_sample":
        raise ValueError(f"Expected <traffic_sample>, got <{root[0][0]}>")
    attributes = root[0][1]
    timestamp = parse_timestamp(attributes.get("time_stamp", ""))
    try:
        period = int(attributes.get("period", ""))
    except ValueError as e:
        raise ValueError("No period in the samples") from e
    return timestamp, period, speeds


def parse_incidents(f: BinaryIO) -> Tuple[int, List[Incident]]:
    """Reads incident.xml: the time of the feed and its active incidents.

    Cleared incidents, those of a type that is not known and those without usable coordinates, a name or a
    time are left out. The text is as the feed has it; incidents_format.clean() is for what is published.
    """
    root = _parse(f, "active_incidents")
    timestamp = parse_timestamp(root.get("time_stamp", ""))
    incidents = []
    for i in root.iter("incident"):
        kind = _INCIDENT_KINDS.get(i.get("event_type", ""))
        lat, lon = _float(i.get("lat")), _float(i.get("lon"))
        name = i.get("name", "")
        if kind is None or not name or i.get("cleared") == "true":
            continue
        if lat is None or lon is None or abs(lat) > 90 or abs(lon) > 180:
            continue
        try:
            reported = parse_timestamp(i.get("event_date", ""))
        except ValueError:
            continue
        lanes = tuple(_LANE_IMPACT.get(c, 0) for c in i.get("impact", "")[1:-1])
        incidents.append(
            Incident(
                name,
                kind,
                reported,
                i.get("detail", ""),
                i.get("lane_code", ""),
                i.get("road", ""),
                i.get("dir", ""),
                i.get("location", ""),
                lat,
                lon,
                lanes,
                i.get("confirmed") == "true",
            )
        )
    return timestamp, incidents
