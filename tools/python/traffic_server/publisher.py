"""Turns the speeds of a traffic feed into the traffic files the app downloads."""

import os
import statistics
import tempfile
from typing import Dict, List, Optional, Tuple

from traffic_server import matcher
from traffic_server import traffic_format as tf

# kSpeedGroupThresholdPercentage of libs/traffic/speed_groups.cpp: up to 8 % of the free-flow speed is G0, ...
_THRESHOLDS = ((8, tf.G0), (16, tf.G1), (33, tf.G2), (58, tf.G3), (83, tf.G4))

MATCH_SUFFIX = ".match.json"
TRAFFIC_SUFFIX = ".traffic"

# (map version, region name) -> the road segments of the stations.
Regions = Dict[Tuple[int, str], Dict[str, matcher.Station]]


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


def current_speeds(smoother: Smoother, now: int, max_age_s: int) -> Dict[str, float]:
    """No speeds at all if the feed has stopped: old traffic is worse than no traffic."""
    latest = smoother.latest
    if latest is None or now - latest > max_age_s:
        return {}
    return smoother.speeds(latest)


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


def publish(regions: Regions, speeds: Dict[str, float], out_dir: str) -> int:
    """Writes <out_dir>/<map version>/<Region>.traffic. Returns the number of files that changed.

    A file is replaced in one step, so a web server never sends half of it, and a file that
    did not change is left alone, so the web server keeps answering "not modified".
    """
    changed = 0
    for (version, region), matching in regions.items():
        data = tf.encode(build_runs(matching, speeds))
        version_dir = os.path.join(out_dir, str(version))
        os.makedirs(version_dir, exist_ok=True)
        path = os.path.join(version_dir, region + TRAFFIC_SUFFIX)
        try:
            with open(path, "rb") as f:
                if f.read() == data:
                    continue
        except FileNotFoundError:
            pass
        # The temporary file is outside of what the web server serves by name.
        fd, tmp = tempfile.mkstemp(dir=out_dir, prefix=".tmp-")
        try:
            with os.fdopen(fd, "wb") as f:
                f.write(data)
            os.chmod(tmp, 0o644)
            os.replace(tmp, path)
        except BaseException:
            os.unlink(tmp)
            raise
        changed += 1
    return changed
