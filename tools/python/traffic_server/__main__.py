"""Traffic server: turns an open traffic feed into the static files the app downloads.

  python3 -m traffic_server match   --roads R.roads.tsv --out match/261110/R.match.json [--config metro_config.xml.gz]
  python3 -m traffic_server publish --match match --out www [--once] [--samples stat_sample.xml.gz]

See docs/TRAFFIC_SERVER.md.
"""

import argparse
import gzip
import io
import logging
import os
import sys
import time
import urllib.error
import urllib.request
from typing import Optional, Tuple

from traffic_server import matcher, mndot, publisher

# Says what the client is; nothing about who runs it.
USER_AGENT = "traffic-server/1"
TIMEOUT_S = 20
# The feed is a few hundred kilobytes; anything much larger is not the feed.
MAX_DOWNLOAD = 64 << 20

log = logging.getLogger("traffic_server")


def _read(source: str, etag: Optional[str] = None) -> Tuple[Optional[bytes], Optional[str]]:
    """Reads a file or an http(s) URL. Returns (None, etag) if the URL has not changed since |etag|."""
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
        if len(data) > MAX_DOWNLOAD:
            raise ValueError(f"{source} is larger than {MAX_DOWNLOAD} bytes")
    if data[:2] == b"\x1f\x8b":
        with gzip.GzipFile(fileobj=io.BytesIO(data)) as f:
            data = f.read(MAX_DOWNLOAD + 1)
        if len(data) > MAX_DOWNLOAD:
            raise ValueError(f"{source} unpacks to more than {MAX_DOWNLOAD} bytes")
    return data, etag


def cmd_match(args) -> int:
    data, _ = _read(args.config)
    corridors = mndot.parse_config(io.BytesIO(data))
    with open(args.roads, encoding="utf-8") as f:
        roads = matcher.load_roads(f)
    matching = matcher.match(corridors, roads, matcher.Params())

    with_roads = sum(1 for s in matching.values() if s.runs)
    segments = sum(count for s in matching.values() for _, _, count, _ in s.runs)
    print(f"{len(roads)} roads, {len(corridors)} corridors, {len(matching)} active stations")
    print(f"{with_roads} stations matched to {segments} road segments")

    os.makedirs(os.path.dirname(os.path.abspath(args.out)), exist_ok=True)
    with open(args.out, "w", encoding="utf-8") as f:
        f.write(matcher.to_json(matching))
    return 0


def cmd_publish(args) -> int:
    regions = publisher.load_regions(args.match)
    if not regions:
        print(f"No <map version>/<Region>{publisher.MATCH_SUFFIX} in {args.match}", file=sys.stderr)
        return 1
    log.info("Publishing %d regions: %s", len(regions), ", ".join(f"{v}/{r}" for v, r in regions))

    smoother = publisher.Smoother(args.window)
    etag = None
    while True:
        started = time.time()
        try:
            data, etag = _read(args.samples, etag)
            if data is not None:
                timestamp, _, speeds = mndot.parse_samples(io.BytesIO(data))
                smoother.add(timestamp, speeds)
                log.info("Sample of %s: %d stations with a speed", time.strftime("%H:%M:%S", time.gmtime(timestamp)) + "Z", len(speeds))
        except (OSError, ValueError) as e:
            # The last samples stay in use until they are too old.
            log.warning("No new sample: %s", e)

        speeds = publisher.current_speeds(smoother, int(time.time()) if not args.once else (smoother.latest or 0), args.max_age)
        try:
            changed = publisher.publish(regions, speeds, args.out)
            log.info("%d stations with a speed, %d of %d files changed", len(speeds), changed, len(regions))
        except (OSError, ValueError) as e:
            log.error("Cannot publish: %s", e)
            if args.once:
                return 1

        if args.once:
            return 0
        time.sleep(max(1.0, args.interval - (time.time() - started)))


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

    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
