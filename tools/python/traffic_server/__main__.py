"""Traffic server: turns an open traffic feed into the static files the app downloads.

  python3 -m traffic_server match   --roads R.roads.tsv --out match/261110/R.match.json [--config metro_config.xml.gz]
  python3 -m traffic_server publish --match match --out www [--once] [--samples stat_sample.xml.gz] [--crowd-state F]
                                    [--incidents incident.xml.gz | --no-incidents]
  python3 -m traffic_server serve   --public-bucket B --private-bucket P   (on Google Cloud, without a server)
  python3 -m traffic_server rematch --private-bucket P --token-command "..." --work W --traffic-tool T   (once a day)
  python3 -m traffic_server reports --private-bucket P [--trust-forwarded]   (the crowd reports, behind a proxy)

See docs/TRAFFIC_SERVER.md.
"""

import argparse
import gzip
import http.client
import io
import logging
import os
import shlex
import signal
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import zlib
from typing import Callable, List, Optional, Tuple

from traffic_server import (cloud, crowd, gcs, incident_roads, matcher, mndot, publisher, rematch, report_server,
                            roads_index, service, storage)

# Says what the client is; nothing about who runs it.
USER_AGENT = "traffic-server/1"
TIMEOUT_S = 20
# The feed is a few hundred kilobytes; anything much larger is not the feed.
MAX_DOWNLOAD = 8 << 20

# Map files are tens to hundreds of megabytes.
MAX_MAP_DOWNLOAD = 4 << 30
MAP_TIMEOUT_S = 60
TOOL_TIMEOUT_S = 900
TOKEN_COMMAND_TIMEOUT_S = 60
_MAX_TOOL_TEXT = 300
# tools/python/traffic_server/__main__.py
REPOSITORY = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

log = logging.getLogger("traffic_server")


def _read(source: str, etag: Optional[str] = None) -> Tuple[Optional[bytes], Optional[str]]:
    """Reads a file or an http(s) URL. Returns (None, etag) if the URL has not changed since |etag|.

    Raises OSError if the source cannot be read and ValueError if it is not what it should be.
    """
    if not source.startswith(("http://", "https://")):
        with open(source, "rb") as f:
            data = f.read()
    else:
        request = urllib.request.Request(source, headers={"User-Agent": USER_AGENT})
        if etag:
            request.add_header("If-None-Match", etag)
        try:
            with urllib.request.urlopen(request, timeout=TIMEOUT_S) as response:
                data = response.read(MAX_DOWNLOAD + 1)
                etag = response.headers.get("ETag")
        except urllib.error.HTTPError as e:
            if e.code == 304:
                return None, etag
            raise
        except http.client.HTTPException as e:
            # A connection that broke in the middle, or a server that does not speak HTTP: not OSErrors by themselves.
            raise OSError(f"{source}: {type(e).__name__}: {e}") from e
        if len(data) > MAX_DOWNLOAD:
            raise ValueError(f"{source} is larger than {MAX_DOWNLOAD} bytes")
    if data[:2] == b"\x1f\x8b":
        try:
            with gzip.GzipFile(fileobj=io.BytesIO(data)) as f:
                data = f.read(MAX_DOWNLOAD + 1)
        except (EOFError, zlib.error) as e:
            # A download that ended early. (gzip.BadGzipFile is an OSError already.)
            raise ValueError(f"{source} is not a complete gzip file: {e}") from e
        if len(data) > MAX_DOWNLOAD:
            raise ValueError(f"{source} unpacks to more than {MAX_DOWNLOAD} bytes")
    return data, etag


def sample_reader(source: str) -> Callable[[], Optional[publisher.Sample]]:
    """The function that reads the next sample; it returns None if the feed has not changed."""
    etag: Optional[str] = None

    def read() -> Optional[publisher.Sample]:
        nonlocal etag
        data, new_etag = _read(source, etag)
        if data is None:
            return None
        timestamp, _, speeds = mndot.parse_samples(io.BytesIO(data))
        # Only now: with the ETag of a body that could not be read, the server would answer
        # "not modified" until the feed changes, and we would never ask for that body again.
        etag = new_etag
        return timestamp, speeds

    return read


# The incidents are read after the speeds, in the same cycle: a server that answers slowly, or a byte at a time, must
# not hold back the traffic files. The deadline is checked between reads of the socket, each of which waits at most
# the time left (and never more than the socket timeout): past the connection, the read ends at the deadline.
INCIDENTS_DEADLINE_S = 5.0
INCIDENTS_SOCKET_TIMEOUT_S = 2.0
# The feed is a few kilobytes (833 bytes on 2026-11-29, 8 incidents).
INCIDENTS_MAX_BYTES = 1 << 20
INCIDENTS_MAX_INFLATED = 4 << 20
_BLOCK = 1 << 14


def _set_timeout(response, timeout_s: float) -> None:
    """The timeout of the socket under an http.client.HTTPResponse, which urllib does not offer to change."""
    sock = getattr(getattr(getattr(response, "fp", None), "raw", None), "_sock", None)
    if sock is not None:
        sock.settimeout(timeout_s)


def _read_incidents(source: str, deadline_s: float, clock: Callable[[], float], opener) -> bytes:
    started = clock()
    if not source.startswith(("http://", "https://")):
        with open(source, "rb") as f:
            data = f.read(INCIDENTS_MAX_BYTES + 1)
    else:
        request = urllib.request.Request(source, headers={"User-Agent": USER_AGENT})
        blocks = []
        size = 0
        try:
            with opener(request, timeout=min(INCIDENTS_SOCKET_TIMEOUT_S, deadline_s)) as response:
                # read1(): what one read of the socket gives. read(n) waits for all n bytes, and a server that
                # sends a byte at a time below the socket timeout would never let it look at the clock.
                read = getattr(response, "read1", response.read)
                while True:
                    left = deadline_s - (clock() - started)
                    if left <= 0:
                        raise TimeoutError(f"The incidents took more than {deadline_s} s")
                    _set_timeout(response, min(INCIDENTS_SOCKET_TIMEOUT_S, left))
                    block = read(_BLOCK)
                    if not block:
                        break
                    size += len(block)
                    if size > INCIDENTS_MAX_BYTES:
                        break
                    blocks.append(block)
        except http.client.HTTPException as e:
            raise OSError(f"{source}: {type(e).__name__}") from None
        data = b"".join(blocks) + (b"?" if size > INCIDENTS_MAX_BYTES else b"")
    if len(data) > INCIDENTS_MAX_BYTES:
        raise ValueError(f"The incidents are larger than {INCIDENTS_MAX_BYTES} bytes")
    if data[:2] == b"\x1f\x8b":
        inflater = zlib.decompressobj(wbits=16 + zlib.MAX_WBITS)
        try:
            data = inflater.decompress(data, INCIDENTS_MAX_INFLATED + 1)
        except zlib.error as e:
            raise ValueError(f"The incidents are not gzip: {e}") from None
        if len(data) > INCIDENTS_MAX_INFLATED:
            raise ValueError(f"The incidents unpack to more than {INCIDENTS_MAX_INFLATED} bytes")
        if not inflater.eof:
            raise ValueError("The incidents are not a complete gzip file")
    return data


def incidents_reader(
    source: str,
    deadline_s: float = INCIDENTS_DEADLINE_S,
    clock: Callable[[], float] = time.monotonic,
    opener=urllib.request.urlopen,
) -> publisher.IncidentsFeed:
    """The function that reads the incidents feed, whole every time (it is a few kilobytes), within |deadline_s|:
    TimeoutError after it."""

    def read() -> Tuple[int, List[mndot.Incident]]:
        return mndot.parse_incidents(io.BytesIO(_read_incidents(source, deadline_s, clock, opener)))

    return read


def _incident_roads_path(match_dir: str, key: Tuple[int, str]) -> str:
    return os.path.join(match_dir, str(key[0]), key[1] + incident_roads.SUFFIX)


def local_incident_roads(match_dir: str) -> publisher.IncidentRoadsOf:
    """The roads incidents are placed on, of <match_dir>/<map version>/<Region>.incident_roads.json.gz (written by
    match), read again as the serverless publisher reads its objects."""

    def read(key: Tuple[int, str]) -> Optional[bytes]:
        try:
            with open(_incident_roads_path(match_dir, key), "rb") as f:
                return f.read(incident_roads.MAX_INFLATED + 1)
        except FileNotFoundError:
            return None

    return incident_roads.Cache(read, cloud.REGIONS_TTL_S).get


def cmd_match(args) -> int:
    data, _ = _read(args.config)
    corridors = mndot.parse_config(io.BytesIO(data))
    with open(args.roads, encoding="utf-8") as f:
        roads = matcher.load_roads(f)
    matching = matcher.match(corridors, roads, matcher.Params())

    print(f"{len(roads)} roads, {len(corridors)} corridors")
    print(matcher.report(corridors, matching))

    os.makedirs(os.path.dirname(os.path.abspath(args.out)), exist_ok=True)
    with open(args.out, "w", encoding="utf-8") as f:
        f.write(matcher.to_json(matching))
    # Beside it, what publish places incidents on.
    base = args.out[: -len(publisher.MATCH_SUFFIX)] if args.out.endswith(publisher.MATCH_SUFFIX) else args.out
    with open(base + incident_roads.SUFFIX, "wb") as f:
        f.write(incident_roads.build(roads))
    return 0


def crowd_reader(path: Optional[str]) -> Callable[[float], publisher.CrowdRuns]:
    """The crowd runs of the state in |path| at a time, read anew every time; none without a usable state."""

    def read(now: float) -> publisher.CrowdRuns:
        if not path:
            return {}
        try:
            with open(path, "rb") as f:
                # One byte more than crowd_runs() takes: a larger file is refused there, not read whole.
                data: Optional[bytes] = f.read(cloud.CROWD_MAX_BYTES + 1)
        except FileNotFoundError:
            data = None
        except OSError as e:
            log.warning("Cannot read %s: %s", path, e)
            data = None
        return cloud.crowd_runs(data, now)[1]

    return read


def _publish_once(
    regions: publisher.Regions,
    read: Callable[[], Optional[publisher.Sample]],
    out_dir: str,
    crowd_runs: Callable[[float], publisher.CrowdRuns],
    incidents: Optional[Tuple[publisher.IncidentsFeed, publisher.IncidentRoadsOf]] = None,
) -> int:
    """Publishes one sample as it is, whatever its age. Without a sample the files stay as they are.
    The crowd state and the incidents are used only when they are recent, as in every cycle."""
    try:
        sample = read()
    except (OSError, ValueError) as e:
        log.error("No sample: %s", e)
        return 1
    if sample is None:
        log.error("No sample")
        return 1
    timestamp, speeds = sample
    log.info("Sample of %sZ: %d stations with a speed", time.strftime("%H:%M:%S", time.gmtime(timestamp)), len(speeds))
    now = time.time()
    files = None
    if incidents is not None:
        found = publisher.incident_files(incidents[0], incidents[1], regions, now)
        files = found.files
        if found.count is not None:
            log.info("%d incidents, %d placed on a road, %d closing it", found.count, found.placed, found.closing)
    changed, failed = publisher.write_files(regions, speeds, out_dir, now, crowd_runs(now), files)
    log.info("%d of %d files changed", changed, len(regions))
    return 1 if failed else 0


def _stop(signum, frame) -> None:
    # Only the first signal: a second one must not interrupt the writing of the "no traffic" files.
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
    signal.signal(signal.SIGINT, signal.SIG_IGN)
    # Being told to stop is not a failure; Ctrl-C ends with the code a shell expects.
    raise SystemExit(0 if signum == signal.SIGTERM else 128 + signum)


def cmd_publish(args) -> int:
    regions = publisher.load_regions(args.match)
    if not regions:
        print(f"No <map version>/<Region>{publisher.MATCH_SUFFIX} in {args.match}", file=sys.stderr)
        return 1
    log.info("Publishing %d regions: %s", len(regions), ", ".join(f"{v}/{r}" for v, r in regions))

    publisher.remove_leftovers(args.out)
    read = sample_reader(args.samples)
    crowd_runs = crowd_reader(args.crowd_state)
    incidents = (incidents_reader(args.incidents), local_incident_roads(args.match)) if args.incidents else None
    if args.once:
        return _publish_once(regions, read, args.out, crowd_runs, incidents)

    # As exceptions in the loop, so that it leaves "no traffic" behind. See Publisher.run().
    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)
    publisher.Publisher(
        regions, args.out, read, args.window, args.max_age, crowd=crowd_runs,
        read_incidents=incidents[0] if incidents else None, incident_roads=incidents[1] if incidents else None,
    ).run(args.interval)
    return 0


def cmd_serve(args) -> int:
    if not args.public_bucket or not args.private_bucket:
        print(
            "serve needs --public-bucket and --private-bucket, or TRAFFIC_PUBLIC_BUCKET and TRAFFIC_PRIVATE_BUCKET",
            file=sys.stderr,
        )
        return 2
    if args.public_bucket == args.private_bucket:
        # The state and the match files are nobody's business, and the app does not look for them.
        print("serve needs two buckets: everybody can read the public one", file=sys.stderr)
        return 2

    client = gcs.Client()
    public = storage.GcsStore(client, args.public_bucket)
    private = storage.GcsStore(client, args.private_bucket)
    read = sample_reader(args.samples)
    read_incidents = incidents_reader(args.incidents) if args.incidents else None

    def cycle() -> dict:
        return cloud.run_once(public, private, read, time.time(), args.window, args.max_age,
                              read_incidents=read_incidents)

    port = args.port if args.port is not None else service.port_from(os.environ)
    server = service.make_server(port, cycle)
    log.info("Serving on port %d: gs://%s for the app, gs://%s for the rest", port, args.public_bucket, args.private_bucket)
    service.run(server)
    return 0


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


def download(url: str, path: str, max_size: int = MAX_MAP_DOWNLOAD) -> None:
    """Writes the whole of |url| to |path|. Raises OSError, or ValueError if it is larger than |max_size|."""
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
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


def roads_exporter(traffic_tool: str, resources: str) -> Callable[[str, str], None]:
    """traffic_tool --dump_roads, as a function of the map file and the output path."""

    def export(mwm: str, out: str) -> None:
        argv = [traffic_tool, "--mwm", mwm, "--resources_path", resources, "--dump_roads", out]
        try:
            done = subprocess.run(argv, capture_output=True, text=True, timeout=TOOL_TIMEOUT_S)
        except subprocess.SubprocessError as e:
            raise OSError(f"{traffic_tool}: {type(e).__name__}") from None
        if done.returncode != 0:
            said = " ".join(done.stderr.split())[-_MAX_TOOL_TEXT:]
            raise OSError(f"{traffic_tool}: exit code {done.returncode}: {said}")

    return export


def cmd_rematch(args) -> int:
    if not args.private_bucket:
        print("rematch needs --private-bucket or TRAFFIC_PRIVATE_BUCKET", file=sys.stderr)
        return 2
    try:
        version = args.map_version or rematch.map_version(args.countries)
        client = gcs.Client(token_source=token_command(args.token_command) if args.token_command else None)
        store = storage.GcsStore(client, args.private_bucket)
        regions = args.regions or rematch.served_regions(store)
        if not regions:
            print("The bucket has no match files to take the regions from: name them with --regions", file=sys.stderr)
            return 1
        data, _ = _read(args.config)
        corridors = mndot.parse_config(io.BytesIO(data))
    except (OSError, ValueError) as e:
        print(f"Nothing was matched: {type(e).__name__}: {e}", file=sys.stderr)
        return 1

    roads_of = rematch.roads_source(args.work, args.maps_url, download, roads_exporter(args.traffic_tool, args.resources))
    results = rematch.rematch(version, regions, corridors, roads_of, store, args.min_share)
    for r in results:
        detail = f" ({r.detail})" if r.detail else ""
        print(f"{version}/{r.region}: {r.action}, {r.stations} stations with roads{detail}")
    # Of every index in the bucket, also when a region failed: the report server knows the regions from it.
    try:
        manifest = rematch.update_manifest(store)
    except OSError as e:
        print(f"{roads_index.MANIFEST_NAME}: {rematch.FAILED} ({type(e).__name__}: {e})"[:300])
        return 1
    print(f"{roads_index.MANIFEST_NAME}: {manifest}")
    return 0 if rematch.ok(results) else 1


def cmd_reports(args) -> int:
    if bool(args.private_bucket) == bool(args.state_dir):
        print("reports needs --private-bucket (or TRAFFIC_PRIVATE_BUCKET) or --state-dir, not both", file=sys.stderr)
        return 2
    if args.k < 1:
        print("--k must be at least 1", file=sys.stderr)
        return 2
    if args.state_dir:
        store: storage.Store = storage.DirStore(args.state_dir)
    else:
        store = storage.GcsStore(gcs.Client(), args.private_bucket)
    roads = report_server.Roads(store, time.time)
    aggregator = crowd.Aggregator(roads, args.k)
    server = report_server.make_server(args.host, args.port, aggregator, time.time, args.trust_forwarded, roads)
    stop = threading.Event()

    def on_signal(signum, frame) -> None:
        # Not stop.set() here: the main thread may be inside stop.wait(), holding the lock that set() takes.
        threading.Thread(target=stop.set).start()

    signal.signal(signal.SIGTERM, on_signal)
    signal.signal(signal.SIGINT, on_signal)
    report_server.run(server, aggregator, store, time.time, stop)
    return 0


def _incidents_arguments(parser: argparse.ArgumentParser) -> None:
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--incidents", default=mndot.BASE_URL + mndot.INCIDENTS_FILE,
                       help="incident.xml(.gz), a file or a URL; incidents files are written beside the traffic files")
    group.add_argument("--no-incidents", dest="incidents", action="store_const", const="", help="no incidents files")


def main() -> int:
    parser = argparse.ArgumentParser(prog="traffic_server", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)

    m = sub.add_parser("match", help="find the road segments of the stations of the feed, once per map file")
    m.add_argument("--roads", required=True, help="output of traffic_tool --dump_roads for the map file")
    m.add_argument("--config", default=mndot.BASE_URL + mndot.CONFIG_FILE, help="metro_config.xml(.gz), a file or a URL")
    m.add_argument("--out", required=True, help=f"<dir>/<map version>/<Region>{publisher.MATCH_SUFFIX}")
    m.set_defaults(func=cmd_match)

    p = sub.add_parser("publish", help="write the traffic files, every --interval seconds")
    p.add_argument("--match", required=True, help="directory with the output of match for every map file")
    p.add_argument("--out", required=True, help="directory a web server serves as the traffic base URL")
    p.add_argument("--samples", default=mndot.BASE_URL + mndot.SAMPLES_FILE, help="stat_sample.xml(.gz), a file or a URL")
    p.add_argument("--interval", type=int, default=30, help="seconds between two requests to the feed")
    p.add_argument("--window", type=int, default=90, help="seconds of samples the published speed is the median of")
    p.add_argument("--max-age", type=int, default=300, help="seconds after which the last sample is no longer published")
    p.add_argument("--once", action="store_true", help="publish one sample and exit")
    p.add_argument(
        "--crowd-state", help="state.json of the report server (reports --state-dir D writes D/crowd/state.json)"
    )
    _incidents_arguments(p)
    p.set_defaults(func=cmd_publish)

    s = sub.add_parser("serve", help="an HTTP server that writes the traffic files to a bucket, once per POST /")
    s.add_argument("--public-bucket", default=os.environ.get("TRAFFIC_PUBLIC_BUCKET"), help="bucket the app downloads from; or TRAFFIC_PUBLIC_BUCKET")
    s.add_argument("--private-bucket", default=os.environ.get("TRAFFIC_PRIVATE_BUCKET"), help="bucket with match/ and state/; or TRAFFIC_PRIVATE_BUCKET")
    s.add_argument("--samples", default=mndot.BASE_URL + mndot.SAMPLES_FILE, help="stat_sample.xml(.gz), a file or a URL")
    s.add_argument("--window", type=int, default=90, help="seconds of samples the published speed is the median of")
    s.add_argument("--max-age", type=int, default=300, help="seconds after which the last sample is no longer published")
    s.add_argument("--port", type=int, help=f"or PORT, which Cloud Run sets; {service.DEFAULT_PORT} without")
    _incidents_arguments(s)
    s.set_defaults(func=cmd_serve)

    r = sub.add_parser("rematch", help="match the map version of the app against today's stations and upload what changed")
    r.add_argument("--private-bucket", default=os.environ.get("TRAFFIC_PRIVATE_BUCKET"), help="bucket with match/; or TRAFFIC_PRIVATE_BUCKET")
    r.add_argument("--token-command", help="command that prints an access token for the bucket; without it the metadata server is asked")
    r.add_argument("--map-version", type=int, help="by default that of --countries")
    r.add_argument("--countries", default=os.path.join(REPOSITORY, "data", "countries.json"), help="countries.json of the app")
    r.add_argument("--regions", nargs="+", help="by default the regions of the newest map version in the bucket")
    r.add_argument("--work", required=True, help="directory that keeps the exported roads")
    r.add_argument("--traffic-tool", required=True, help="the built traffic_tool")
    r.add_argument("--resources", default=os.path.join(REPOSITORY, "data"), help="the data directory of the repository")
    r.add_argument("--maps-url", default="https://cdn.organicmaps.app/maps/", help="<maps url>/<map version>/<Region>.mwm is downloaded")
    r.add_argument("--config", default=mndot.BASE_URL + mndot.CONFIG_FILE, help="metro_config.xml(.gz), a file or a URL")
    r.add_argument("--min-share", type=float, default=rematch.MIN_SHARE, help="a matching with fewer stations than this share of the one before is not uploaded")
    r.set_defaults(func=cmd_rematch)

    c = sub.add_parser(
        "reports", help="an HTTP server that takes the speed reports of the phones and writes the crowd jams"
    )
    c.add_argument(
        "--private-bucket",
        default=os.environ.get("TRAFFIC_PRIVATE_BUCKET"),
        help="bucket with roads/, gets crowd/; or TRAFFIC_PRIVATE_BUCKET",
    )
    c.add_argument("--state-dir", help="a directory instead of the bucket, for a run on a desk")
    c.add_argument("--host", default="127.0.0.1", help="address to listen on; the proxy in front is on this machine")
    c.add_argument("--port", type=int, default=8081)
    c.add_argument(
        "--trust-forwarded",
        action="store_true",
        help="the sender is the last entry of X-Forwarded-For of a loopback peer",
    )
    c.add_argument("--k", type=int, default=crowd.K_SENDERS, help="senders that must agree on a jam")
    c.set_defaults(func=cmd_reports)

    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
