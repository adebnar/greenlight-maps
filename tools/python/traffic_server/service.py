"""The HTTP face of the serverless publisher: a scheduler posts to it, and every post is one cycle.

Who may post is for the platform to decide (Cloud Run checks the token of the scheduler before the
request gets here). Nothing of a request is logged or sent back: its headers have that token.
"""

import http.server
import json
import logging
import signal
import sys
from typing import Callable, Mapping, Optional, TextIO

DEFAULT_PORT = 8080
# The scheduler sends no body to speak of, and none is used.
MAX_BODY = 1 << 16
# For a client that connects and says nothing: the server does one thing at a time.
REQUEST_TIMEOUT_S = 30
_MAX_ERROR_TEXT = 200

log = logging.getLogger(__name__)


def port_from(environ: Mapping[str, str]) -> int:
    """Cloud Run tells the port in PORT."""
    return int(environ.get("PORT", DEFAULT_PORT))


def _log_line(summary: dict) -> str:
    """One line of JSON, which Cloud Logging takes apart: the severity, the message and the numbers."""
    if "error" in summary:
        message = f"Cycle failed: {summary['error']}"
    else:
        message = "Cycle: %s stations with a speed, %s%s of %s files changed, %s failed%s" % (
            summary.get("stations"),
            # Stations without a speed that have an estimate from their neighbours in the files.
            f"{summary['filled_stations']} estimated, " if summary.get("filled_stations") else "",
            summary.get("changed"),
            summary.get("regions"),
            summary.get("failed"),
            ", no traffic (feed stopped)" if summary.get("stale") else "",
        )
        if summary.get("crowd_runs"):
            message += f", {summary['crowd_runs']} crowd stretches"
        # Only in a summary that knows of the crowd.
        if "crowd_age" in summary and summary["crowd_age"] is None:
            message += ", no crowd state"
        # Only in a summary of a publisher with an incidents feed.
        if "incidents" in summary:
            if summary["incidents"] is None:
                message += f", no incidents ({summary.get('incidents_error')})"
            else:
                message += f", {summary['incidents']} incidents ({summary.get('incidents_placed')} placed, " \
                           f"{summary.get('incidents_closing')} closing)"
                if summary.get("incidents_held_s") is not None:
                    message += f" of the feed of {summary['incidents_held_s']} s ago ({summary.get('incidents_error')})"
        if summary.get("errors"):
            message += "; " + "; ".join(str(e) for e in summary["errors"])
    return json.dumps({"severity": "INFO" if summary.get("ok") else "ERROR", "message": message, **summary})


def make_server(
    port: int, cycle: Callable[[], dict], host: str = "0.0.0.0", out: Optional[TextIO] = None
) -> http.server.HTTPServer:
    """POST / calls |cycle| and answers with its summary, 200 if the summary is "ok" and 500 if not
    or if it raised. GET / is the health check. One line per cycle goes to |out|, the standard output.

    The server is not threaded: a request waits until the one before it is answered, so no two cycles
    ever run at once in this process.
    """

    class Handler(http.server.BaseHTTPRequestHandler):
        server_version = "traffic-server"
        sys_version = ""
        timeout = REQUEST_TIMEOUT_S

        def log_message(self, format, *args):
            # The line of the cycle is all there is to say. And nothing of the request is written anywhere.
            pass

        def _answer(self, status: int, content_type: str, body: bytes, allow: Optional[str] = None) -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            if allow:
                self.send_header("Allow", allow)
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)

        def _is_root(self) -> bool:
            return self.path.split("?", 1)[0] == "/"

        def do_GET(self):
            if self._is_root():
                self._answer(200, "text/plain; charset=utf-8", b"ok\n")
            else:
                self._answer(404, "text/plain; charset=utf-8", b"Not found\n")

        def do_POST(self):
            if not self._is_root():
                return self._answer(404, "text/plain; charset=utf-8", b"Not found\n")
            try:
                length = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                return self._answer(400, "text/plain; charset=utf-8", b"Bad Content-Length\n")
            if not 0 <= length <= MAX_BODY:
                return self._answer(413, "text/plain; charset=utf-8", b"Too large\n")
            # Read and dropped: closing a connection with unread data can lose the answer.
            self.rfile.read(length)

            try:
                summary = cycle()
                status = 200 if summary["ok"] else 500
                line, body = _log_line(summary), json.dumps(summary).encode()
            except Exception as e:
                # Whatever it is, the next call may fare better.
                log.exception("The cycle failed")
                summary = {"ok": False, "error": f"{type(e).__name__}: {e}"[:_MAX_ERROR_TEXT]}
                status = 500
                line, body = _log_line(summary), json.dumps(summary).encode()
            print(line, file=out or sys.stdout, flush=True)
            self._answer(status, "application/json", body)

        def _not_allowed(self):
            self._answer(405, "text/plain; charset=utf-8", b"Method not allowed\n", allow="GET, POST")

        do_PUT = do_DELETE = do_PATCH = do_HEAD = do_OPTIONS = _not_allowed

    return http.server.HTTPServer((host, port), Handler)


def run(server: http.server.HTTPServer) -> None:
    """Serves until SIGTERM or SIGINT. A cycle that is running then is finished first, state and all:
    the platform stops instances that have nothing to do all the time, and waits ten seconds for it.
    """
    stopping = False

    def stop(signum, frame) -> None:
        nonlocal stopping
        stopping = True

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    # How long handle_request() waits for a request before it looks at |stopping| again.
    server.timeout = 1
    try:
        while not stopping:
            server.handle_request()
    finally:
        server.server_close()
