"""Keeps the match files of the serverless publisher up to date, to be run once a day.

A match file is for one build of one map file and for the stations of the feed as they were that day.
Both change: the app gets a new map version with every release, and the feed gets and loses stations.
For every region this matches the map version of the app against the configuration of today and
uploads the result if it differs from what the store has.

The roads of a map file are exported once (by traffic_tool, from a downloaded map file) and kept in
the work directory; the map file is not kept.
"""

import http.client
import json
import os
import shlex
import subprocess
import urllib.error
import urllib.parse
import urllib.request
from typing import Callable, Dict, List, NamedTuple, Optional, Tuple

from traffic_server import incident_roads, matcher, mndot, roads_index, runs, sources
from traffic_server.storage import Store

UPLOADED = "uploaded"
UNCHANGED = "unchanged"
# The new matching has far fewer stations than the one before: more likely a broken map file,
# configuration or matcher than the truth. What the store has stays.
REFUSED = "refused"
FAILED = "failed"

# Of the stations with roads of the matching before.
MIN_SHARE = 0.8

MATCH_CONTENT_TYPE = "application/json"
MATCH_CACHE_CONTROL = "no-store"
MWM_SUFFIX = ".mwm"
# Not ".roads.tsv": those exports do not tell motorways from trunk roads and must not be read.
ROADS_SUFFIX = ".roads2.tsv"
_MAX_ERROR_TEXT = 200
# Classes every road export must have, not as links.
CHECKED_CLASSES = ("motorway", "trunk")
# Map files are tens to hundreds of megabytes.
MAX_MAP_DOWNLOAD = 4 << 30
MAP_TIMEOUT_S = 60
TOOL_TIMEOUT_S = 900
TOKEN_COMMAND_TIMEOUT_S = 60
_MAX_TOOL_TEXT = 300
# Where a workflow keeps the access token for --token-command "printenv TRAFFIC_ACCESS_TOKEN".
TOKEN_VARIABLE = "TRAFFIC_ACCESS_TOKEN"

RoadsOf = Callable[[int, str], List[matcher.Road]]


class Result(NamedTuple):
    region: str
    action: str
    # Stations with road segments in the new matching; 0 if there is none.
    stations: int
    detail: str


def ok(results: List[Result]) -> bool:
    return bool(results) and all(r.action in (UPLOADED, UNCHANGED) for r in results)


def with_roads(matching: Dict[str, matcher.Station]) -> int:
    return sum(1 for st in matching.values() if st.runs)


def map_version(countries_path: str) -> int:
    """The map version an app built from this countries.json downloads."""
    with open(countries_path, encoding="utf-8") as f:
        try:
            version = json.load(f)["v"]
        except (ValueError, KeyError, TypeError):
            raise ValueError(f"{countries_path} has no map version") from None
    if type(version) is not int or version <= 0:
        raise ValueError(f"{countries_path} has no map version")
    return version


def _names(store: Store) -> List[Tuple[int, str]]:
    """(map version, region) of the match files of the store."""
    found = []
    for name in store.list(runs.MATCH_PREFIX):
        parts = name.split("/")
        if len(parts) == 3 and parts[1].isdigit() and parts[2].endswith(runs.MATCH_SUFFIX):
            region = parts[2][: -len(runs.MATCH_SUFFIX)]
            if region:
                found.append((int(parts[1]), region))
    return found


def _name(version: int, region: str) -> str:
    return f"{runs.MATCH_PREFIX}{version}/{region}{runs.MATCH_SUFFIX}"


def served_regions(store: Store) -> List[str]:
    """The regions of the newest map version in the store: what is served is what gets a new version."""
    names = _names(store)
    if not names:
        return []
    newest = max(version for version, _ in names)
    return sorted(region for version, region in names if version == newest)


def _reference(store: Store, names: List[Tuple[int, str]], version: int,
               region: str) -> Tuple[Optional[bytes], Optional[int]]:
    """(the match file of this version, stations with roads of the matching to compare with).

    The matching to compare with is that of this version, or of the newest version before it.
    One that cannot be read is no reference.
    """
    current = store.read(_name(version, region)) if (version, region) in names else None
    data = current
    if data is None:
        before = [v for v, r in names if r == region and v < version]
        data = store.read(_name(max(before), region)) if before else None
    if data is None:
        return current, None
    try:
        return current, with_roads(matcher.from_json(data.decode("utf-8")))
    except (ValueError, LookupError, TypeError, AttributeError, ArithmeticError):
        return current, None


def _check_classes(roads: List[matcher.Road], version: int, region: str) -> None:
    """ValueError unless the export has a motorway and a trunk road that are not links. Every region served so far
    has both (the four of Minnesota: hundreds of each), and the server's rule depends on telling them apart: an
    export that writes "motorway" for a trunk road turns waits at red lights into jams, one that writes "trunk" for
    every road leaves no motorway. A region that really lacks one of the two would need an exception here."""
    classes = {road.cls for road in roads if not road.link}
    missing = [cls for cls in CHECKED_CLASSES if cls not in classes]
    if missing:
        raise ValueError(f"The roads of {region} of {version} have no {' and no '.join(missing)}: an export that "
                         "does not tell motorway and trunk roads apart?")


def rematch(
    version: int,
    regions: List[str],
    corridors: List[mndot.Corridor],
    roads_of: RoadsOf,
    store: Store,
    min_share: float = MIN_SHARE,
) -> List[Result]:
    """Matches every region for |version| and writes what changed to match/<version>/ of |store|.

    A region that fails does not stop the others.
    """
    results = []
    names: Optional[List[Tuple[int, str]]] = None
    for region in regions:
        stations = 0
        try:
            if names is None:
                names = _names(store)
            region_roads = roads_of(version, region)
            _check_classes(region_roads, version, region)
            matching = matcher.match(corridors, region_roads, matcher.Params())
            stations = with_roads(matching)
            data = matcher.to_json(matching).encode("utf-8")
            current, reference = _reference(store, names, version, region)
            if data == current:
                result = Result(region, UNCHANGED, stations, "")
            elif reference is not None and stations < min_share * reference:
                result = Result(region, REFUSED, stations, f"{stations} stations with roads, {reference} before")
            else:
                store.write(_name(version, region), data, MATCH_CONTENT_TYPE, MATCH_CACHE_CONTROL)
                detail = f"{reference} stations with roads before" if reference is not None else "new"
                result = Result(region, UPLOADED, stations, detail)
            # The index does not depend on the matching: the server needs it also if the matching is refused.
            index_name = roads_index.name(version, region)
            index = roads_index.build(region_roads)
            if store.read(index_name) != index:
                store.write(index_name, index, MATCH_CONTENT_TYPE, MATCH_CACHE_CONTROL)
            # So do the roads incidents are placed on.
            geometry_name = incident_roads.name(version, region)
            geometry = incident_roads.build(region_roads)
            if store.read(geometry_name) != geometry:
                store.write(geometry_name, geometry, incident_roads.CONTENT_TYPE, MATCH_CACHE_CONTROL)
            results.append(result)
        except (OSError, ValueError) as e:
            results.append(Result(region, FAILED, stations, f"{type(e).__name__}: {e}"[:_MAX_ERROR_TEXT]))
    return results


def update_manifest(store: Store) -> str:
    """Writes roads_index.MANIFEST_NAME, the list of the road indexes of |store|, if it differs from the one there:
    UPLOADED or UNCHANGED. Raises OSError."""
    data = roads_index.build_manifest(roads_index.pairs_of(store.list(roads_index.PREFIX)))
    if store.read(roads_index.MANIFEST_NAME) == data:
        return UNCHANGED
    store.write(roads_index.MANIFEST_NAME, data, MATCH_CONTENT_TYPE, MATCH_CACHE_CONTROL)
    return UPLOADED


def _remove(path: str) -> None:
    try:
        os.remove(path)
    except FileNotFoundError:
        pass


def roads_source(
    work_dir: str,
    maps_url: str,
    download: Callable[[str, str], None],
    export: Callable[[str, str], None],
) -> RoadsOf:
    """The roads of <maps_url>/<version>/<Region>.mwm, kept as <work_dir>/<version>/<Region>.roads2.tsv.

    |download(url, path)| fetches a map file and |export(mwm path, roads path)| is traffic_tool --dump_roads.
    """

    def roads_of(version: int, region: str) -> List[matcher.Road]:
        version_dir = os.path.join(work_dir, str(version))
        path = os.path.join(version_dir, region + ROADS_SUFFIX)
        if not os.path.exists(path):
            os.makedirs(version_dir, exist_ok=True)
            mwm = os.path.join(version_dir, region + MWM_SUFFIX)
            # Under another name until it is whole: a half-written file must not be read the next day.
            part = path + ".part"
            try:
                download(f"{maps_url.rstrip('/')}/{version}/{urllib.parse.quote(region + MWM_SUFFIX, safe='')}", mwm)
                export(mwm, part)
                with open(part, encoding="utf-8") as f:
                    if not matcher.load_roads(f):
                        raise ValueError(f"No roads in {region} of {version}")
                os.replace(part, path)
            finally:
                _remove(mwm)
                _remove(part)
        with open(path, encoding="utf-8") as f:
            return matcher.load_roads(f)

    return roads_of


def download(url: str, path: str, max_size: int = MAX_MAP_DOWNLOAD) -> None:
    """Writes the whole of |url| to |path|. Raises OSError, or ValueError if it is larger than |max_size|."""
    request = urllib.request.Request(url, headers={"User-Agent": sources.USER_AGENT})
    size = 0
    try:
        with urllib.request.urlopen(request, timeout=MAP_TIMEOUT_S) as response, open(path, "wb") as f:
            while True:
                block = response.read(1 << 20)
                if not block:
                    break
                size += len(block)
                if size > max_size:
                    raise ValueError(f"{url} is larger than {max_size} bytes")
                f.write(block)
    except http.client.HTTPException as e:
        raise OSError(f"{url}: {type(e).__name__}: {e}") from e
    except urllib.error.HTTPError as e:
        raise OSError(f"{url}: HTTP {e.code} {e.reason}") from e


def tool_environment() -> Dict[str, str]:
    """The environment without the token for the bucket: the tool reads map files that were downloaded."""
    return {name: value for name, value in os.environ.items() if name != TOKEN_VARIABLE}


def roads_exporter(traffic_tool: str, resources: str) -> Callable[[str, str], None]:
    """traffic_tool --dump_roads, as a function of the map file and the output path."""

    def export(mwm: str, out: str) -> None:
        argv = [traffic_tool, "--mwm", mwm, "--resources_path", resources, "--dump_roads", out]
        try:
            done = subprocess.run(argv, capture_output=True, text=True, timeout=TOOL_TIMEOUT_S, env=tool_environment())
        except subprocess.SubprocessError as e:
            raise OSError(f"{traffic_tool}: {type(e).__name__}") from None
        if done.returncode != 0:
            said = " ".join(done.stderr.split())[-_MAX_TOOL_TEXT:]
            raise OSError(f"{traffic_tool}: exit code {done.returncode}: {said}")

    return export


def token_command(command: str) -> Callable[[], str]:
    """An access token is what |command| prints. Its output is in no message: it may be the token."""
    argv = shlex.split(command)

    def token() -> str:
        try:
            done = subprocess.run(argv, capture_output=True, text=True, timeout=TOKEN_COMMAND_TIMEOUT_S)
        except (OSError, subprocess.SubprocessError) as e:
            raise OSError(f"Token command: {type(e).__name__}") from None
        if done.returncode != 0:
            raise OSError(f"Token command: exit code {done.returncode}")
        return done.stdout.strip()

    return token
