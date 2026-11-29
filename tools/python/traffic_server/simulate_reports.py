"""A test tool: sends one crowd report as several senders to a local report server.

  python3 -m traffic_server.simulate_reports --url http://127.0.0.1:8081/ --region US_Minnesota_Minneapolis \
    --map-version 261110 --feature 5641 --first 0 --last 4 --direction 0 --group 1 --senders 3

Sender i is told apart by `X-Forwarded-For: <sender base><i>` (10.0.0.1, 10.0.0.2, ...). The report server takes
that header only with --trust-forwarded and only from a loopback peer, so this works only against a server started
with --trust-forwarded on the same machine; anywhere else all senders are one. It prints the status of the answer
to each sender, one line each: 204 taken (used or not), 400 refused, 429 over the rate limit.
"""

import argparse
import json
import sys
import time
import urllib.error
import urllib.request
from typing import List, Optional

from traffic_server import traffic_format

TIME_STEP_S = 300
TIMEOUT_S = 10
USER_AGENT = "traffic-report/1"


def report_body(region: str, version: int, fid: int, first: int, last: int, reverse: bool, group: int,
                now: float) -> bytes:
    """The body of a report as the phone sends it: compact, its keys in its order, the time rounded down to 5 min."""
    t = int(now // TIME_STEP_S) * TIME_STEP_S
    doc = {"r": region, "v": version, "f": fid, "a": first, "b": last, "d": int(reverse), "g": group, "t": t}
    return json.dumps(doc, separators=(",", ":")).encode("utf-8")


def senders(base: str, first: int, count: int) -> List[str]:
    """The addresses of |count| senders, numbered from |first|."""
    return [f"{base}{i}" for i in range(first, first + count)]


def report_url(url: str) -> str:
    return url.rstrip("/") + "/report"


def send(url: str, body: bytes, sender: str) -> int:
    """POSTs |body| to |url| as |sender|; the status of the answer."""
    request = urllib.request.Request(url, data=body, method="POST", headers={
        "Content-Type": "application/json", "User-Agent": USER_AGENT, "X-Forwarded-For": sender})
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT_S) as response:
            return response.status
    except urllib.error.HTTPError as e:
        e.close()
        return e.code


def _bounded(low: int, high: Optional[int] = None):
    def parse(text: str) -> int:
        value = int(text)
        if value < low or (high is not None and value > high):
            raise argparse.ArgumentTypeError(f"{value} is not within {low}..{'' if high is None else high}")
        return value

    return parse


def parse_args(argv: List[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="simulate_reports", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--url", required=True, help="base URL of the report server; the report goes to <url>/report")
    parser.add_argument("--region", required=True, help="name of the map file, e.g. US_Minnesota_Minneapolis")
    parser.add_argument("--map-version", type=_bounded(0), required=True)
    parser.add_argument("--feature", type=_bounded(0), required=True, help="feature id of the road")
    last_segment = traffic_format.MAX_SEGMENTS_IN_FEATURE - 1
    parser.add_argument("--first", type=_bounded(0, last_segment), default=0, help="first segment index")
    parser.add_argument("--last", type=_bounded(0, last_segment), default=0, help="last segment index")
    parser.add_argument("--direction", type=_bounded(0, 1), default=0, help="0 forward, 1 reverse")
    parser.add_argument("--group", type=_bounded(0, traffic_format.G5), default=traffic_format.G1,
                        help="speed group 0-5")
    parser.add_argument("--senders", type=_bounded(0), default=3, help="how many senders send the report")
    parser.add_argument("--first-sender", type=_bounded(0), default=1, help="number of the first sender")
    parser.add_argument("--sender-base", default="10.0.0.", help="sender i is <sender base><i>")
    args = parser.parse_args(argv)
    if args.last < args.first:
        parser.error("--last is before --first")
    return args


def main(argv: Optional[List[str]] = None) -> int:
    args = parse_args(sys.argv[1:] if argv is None else argv)
    body = report_body(args.region, args.map_version, args.feature, args.first, args.last, args.direction == 1,
                       args.group, time.time())
    url = report_url(args.url)
    failed = False
    for sender in senders(args.sender_base, args.first_sender, args.senders):
        try:
            status = send(url, body, sender)
        except OSError as e:
            print(f"{sender}: {type(e).__name__}: {e}")
            failed = True
            continue
        print(f"{sender}: {status}")
        failed = failed or status != 204
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
