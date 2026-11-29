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
import io
import logging
import os
import signal
import sys
import threading
import time

from traffic_server import (cloud, crowd, gcs, incident_roads, matcher, mndot, publisher, rematch, report_server,
                            roads_index, service, sources, storage)

# tools/python/traffic_server/__main__.py
REPOSITORY = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

log = logging.getLogger("traffic_server")


def cmd_match(args) -> int:
    data, _ = sources.read(args.config)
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
    read = sources.sample_reader(args.samples)
    crowd_runs = publisher.crowd_reader(args.crowd_state)
    read_incidents = sources.incidents_reader(args.incidents) if args.incidents else None
    incident_roads = publisher.local_incident_roads(args.match)
    if args.once:
        return publisher.publish_once(regions, read, args.out, crowd_runs, read_incidents, incident_roads)

    # As exceptions in the loop, so that it leaves "no traffic" behind. See Publisher.run().
    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)
    publisher.Publisher(regions, args.out, read, args.window, args.max_age, crowd=crowd_runs,
                        read_incidents=read_incidents, incident_roads=incident_roads).run(args.interval)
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
    read = sources.sample_reader(args.samples)
    read_incidents = sources.incidents_reader(args.incidents) if args.incidents else None

    def cycle() -> dict:
        return cloud.run_once(public, private, read, time.time(), args.window, args.max_age,
                              read_incidents=read_incidents)

    port = args.port if args.port is not None else service.port_from(os.environ)
    server = service.make_server(port, cycle)
    log.info("Serving on port %d: gs://%s for the app, gs://%s for the rest", port, args.public_bucket,
             args.private_bucket)
    service.run(server)
    return 0


def cmd_rematch(args) -> int:
    if not args.private_bucket:
        print("rematch needs --private-bucket or TRAFFIC_PRIVATE_BUCKET", file=sys.stderr)
        return 2
    try:
        version = args.map_version or rematch.map_version(args.countries)
        client = gcs.Client(token_source=rematch.token_command(args.token_command) if args.token_command else None)
        store = storage.GcsStore(client, args.private_bucket)
        regions = args.regions or rematch.served_regions(store)
        if not regions:
            print("The bucket has no match files to take the regions from: name them with --regions", file=sys.stderr)
            return 1
        data, _ = sources.read(args.config)
        corridors = mndot.parse_config(io.BytesIO(data))
    except (OSError, ValueError) as e:
        print(f"Nothing was matched: {type(e).__name__}: {e}", file=sys.stderr)
        return 1

    roads_of = rematch.roads_source(args.work, args.maps_url, rematch.download,
                                    rematch.roads_exporter(args.traffic_tool, args.resources))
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
    parser = argparse.ArgumentParser(prog="traffic_server", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    config_url = mndot.BASE_URL + mndot.CONFIG_FILE
    samples_url = mndot.BASE_URL + mndot.SAMPLES_FILE
    public_bucket = os.environ.get("TRAFFIC_PUBLIC_BUCKET")
    private_bucket = os.environ.get("TRAFFIC_PRIVATE_BUCKET")

    m = sub.add_parser("match", help="find the road segments of the stations of the feed, once per map file")
    m.add_argument("--roads", required=True, help="output of traffic_tool --dump_roads for the map file")
    m.add_argument("--config", default=config_url, help="metro_config.xml(.gz), a file or a URL")
    m.add_argument("--out", required=True, help=f"<dir>/<map version>/<Region>{publisher.MATCH_SUFFIX}")
    m.set_defaults(func=cmd_match)

    p = sub.add_parser("publish", help="write the traffic files, every --interval seconds")
    p.add_argument("--match", required=True, help="directory with the output of match for every map file")
    p.add_argument("--out", required=True, help="directory a web server serves as the traffic base URL")
    p.add_argument("--samples", default=samples_url, help="stat_sample.xml(.gz), a file or a URL")
    p.add_argument("--interval", type=int, default=30, help="seconds between two requests to the feed")
    p.add_argument("--window", type=int, default=90, help="seconds of samples the published speed is the median of")
    p.add_argument("--max-age", type=int, default=300,
                   help="seconds after which the last sample is no longer published")
    p.add_argument("--once", action="store_true", help="publish one sample and exit")
    p.add_argument("--crowd-state",
                   help="state.json of the report server (reports --state-dir D writes D/crowd/state.json)")
    _incidents_arguments(p)
    p.set_defaults(func=cmd_publish)

    s = sub.add_parser("serve", help="an HTTP server that writes the traffic files to a bucket, once per POST /")
    s.add_argument("--public-bucket", default=public_bucket,
                   help="bucket the app downloads from; or TRAFFIC_PUBLIC_BUCKET")
    s.add_argument("--private-bucket", default=private_bucket,
                   help="bucket with match/ and state/; or TRAFFIC_PRIVATE_BUCKET")
    s.add_argument("--samples", default=samples_url, help="stat_sample.xml(.gz), a file or a URL")
    s.add_argument("--window", type=int, default=90, help="seconds of samples the published speed is the median of")
    s.add_argument("--max-age", type=int, default=300,
                   help="seconds after which the last sample is no longer published")
    s.add_argument("--port", type=int, help=f"or PORT, which Cloud Run sets; {service.DEFAULT_PORT} without")
    _incidents_arguments(s)
    s.set_defaults(func=cmd_serve)

    r = sub.add_parser("rematch",
                       help="match the map version of the app against today's stations and upload what changed")
    r.add_argument("--private-bucket", default=private_bucket, help="bucket with match/; or TRAFFIC_PRIVATE_BUCKET")
    r.add_argument("--token-command",
                   help="command that prints an access token for the bucket; without it the metadata server is asked")
    r.add_argument("--map-version", type=int, help="by default that of --countries")
    r.add_argument("--countries", default=os.path.join(REPOSITORY, "data", "countries.json"),
                   help="countries.json of the app")
    r.add_argument("--regions", nargs="+", help="by default the regions of the newest map version in the bucket")
    r.add_argument("--work", required=True, help="directory that keeps the exported roads")
    r.add_argument("--traffic-tool", required=True, help="the built traffic_tool")
    r.add_argument("--resources", default=os.path.join(REPOSITORY, "data"),
                   help="the data directory of the repository")
    r.add_argument("--maps-url", default="https://cdn.organicmaps.app/maps/",
                   help="<maps url>/<map version>/<Region>.mwm is downloaded")
    r.add_argument("--config", default=config_url, help="metro_config.xml(.gz), a file or a URL")
    r.add_argument("--min-share", type=float, default=rematch.MIN_SHARE,
                   help="a matching with fewer stations than this share of the one before is not uploaded")
    r.set_defaults(func=cmd_rematch)

    c = sub.add_parser("reports",
                       help="an HTTP server that takes the speed reports of the phones and writes the crowd jams")
    c.add_argument("--private-bucket", default=private_bucket,
                   help="bucket with roads/, gets crowd/; or TRAFFIC_PRIVATE_BUCKET")
    c.add_argument("--state-dir", help="a directory instead of the bucket, for a run on a desk")
    c.add_argument("--host", default="127.0.0.1", help="address to listen on; the proxy in front is on this machine")
    c.add_argument("--port", type=int, default=8081)
    c.add_argument("--trust-forwarded", action="store_true",
                   help="the sender is the last entry of X-Forwarded-For of a loopback peer")
    c.add_argument("--k", type=int, default=crowd.K_SENDERS, help="senders that must agree on a jam")
    c.set_defaults(func=cmd_reports)

    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
