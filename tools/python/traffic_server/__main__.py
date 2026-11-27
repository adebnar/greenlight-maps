"""Traffic server: turns an open traffic feed into the static files the app downloads.

  python3 -m traffic_server match   --roads R.roads.tsv --out match/261110/R.match.json [--config metro_config.xml.gz]
  python3 -m traffic_server publish --match match --out www [--once] [--samples stat_sample.xml.gz]
  python3 -m traffic_server serve   --public-bucket B --private-bucket P   (on Google Cloud, without a server)

See docs/TRAFFIC_SERVER.md.
"""

import argparse
import gzip
import http.client
import io
import logging
import os
import signal
import sys
import time
import urllib.error
import urllib.request
import zlib
from typing import Callable, Optional, Tuple

from traffic_server import cloud, gcs, matcher, mndot, publisher, service, storage

# Says what the client is; nothing about who runs it.
USER_AGENT = "traffic-server/1"
TIMEOUT_S = 20
# The feed is a few hundred kilobytes; anything much larger is not the feed.
MAX_DOWNLOAD = 8 << 20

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
    return 0


def _publish_once(regions: publisher.Regions, read: Callable[[], Optional[publisher.Sample]], out_dir: str) -> int:
    """Publishes one sample as it is, whatever its age. Without a sample the files stay as they are."""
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
    changed, failed = publisher.write_files(regions, speeds, out_dir)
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
    if args.once:
        return _publish_once(regions, read, args.out)

    # As exceptions in the loop, so that it leaves "no traffic" behind. See Publisher.run().
    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)
    publisher.Publisher(regions, args.out, read, args.window, args.max_age).run(args.interval)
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

    def cycle() -> dict:
        return cloud.run_once(public, private, read, time.time(), args.window, args.max_age)

    port = args.port if args.port is not None else service.port_from(os.environ)
    server = service.make_server(port, cycle)
    log.info("Serving on port %d: gs://%s for the app, gs://%s for the rest", port, args.public_bucket, args.private_bucket)
    service.run(server)
    return 0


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
    p.set_defaults(func=cmd_publish)

    s = sub.add_parser("serve", help="an HTTP server that writes the traffic files to a bucket, once per POST /")
    s.add_argument("--public-bucket", default=os.environ.get("TRAFFIC_PUBLIC_BUCKET"), help="bucket the app downloads from; or TRAFFIC_PUBLIC_BUCKET")
    s.add_argument("--private-bucket", default=os.environ.get("TRAFFIC_PRIVATE_BUCKET"), help="bucket with match/ and state/; or TRAFFIC_PRIVATE_BUCKET")
    s.add_argument("--samples", default=mndot.BASE_URL + mndot.SAMPLES_FILE, help="stat_sample.xml(.gz), a file or a URL")
    s.add_argument("--window", type=int, default=90, help="seconds of samples the published speed is the median of")
    s.add_argument("--max-age", type=int, default=300, help="seconds after which the last sample is no longer published")
    s.add_argument("--port", type=int, help=f"or PORT, which Cloud Run sets; {service.DEFAULT_PORT} without")
    s.set_defaults(func=cmd_serve)

    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
