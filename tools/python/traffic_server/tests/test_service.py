import http.client
import io
import json
import threading
import unittest

from traffic_server import service

SUMMARY = {"ok": True, "sample_time": 1795806270, "stations": 2, "stale": False, "changed": 1, "failed": 0, "errors": []}
SECRET = "eyJhbGciOiJSUzI1NiJ9.OIDC-TOKEN"


class ServiceTest(unittest.TestCase):
    def setUp(self):
        self.answers = []
        self.calls = 0
        self.out = io.StringIO()
        # Port 0: any free port, on this machine only.
        self.server = service.make_server(0, self.cycle, host="127.0.0.1", out=self.out)
        self.thread = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.01})
        self.thread.start()
        self.addCleanup(self.stop)

    def stop(self):
        self.server.shutdown()
        self.thread.join()
        self.server.server_close()

    def cycle(self):
        self.calls += 1
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    def request(self, method, path, body=None, headers=None):
        connection = http.client.HTTPConnection("127.0.0.1", self.server.server_address[1], timeout=10)
        try:
            connection.request(method, path, body=body, headers=headers or {})
            response = connection.getresponse()
            return response.status, response.getheader("Content-Type"), response.read()
        finally:
            connection.close()

    def test_post_runs_a_cycle(self):
        self.answers = [SUMMARY]
        status, content_type, body = self.request("POST", "/")
        self.assertEqual((status, content_type), (200, "application/json"))
        self.assertEqual(json.loads(body), SUMMARY)
        self.assertEqual(self.calls, 1)

    def test_one_line_per_cycle(self):
        self.answers = [SUMMARY, {**SUMMARY, "ok": False, "failed": 1, "errors": ["261110/A.traffic: OSError: HTTP 503"]}]
        self.request("POST", "/")
        self.request("POST", "/")
        self.request("GET", "/")
        lines = self.out.getvalue().splitlines()
        self.assertEqual(len(lines), 2)
        first, second = (json.loads(line) for line in lines)
        self.assertEqual((first["severity"], second["severity"]), ("INFO", "ERROR"))
        self.assertEqual(first["stations"], 2)
        self.assertIn("261110/A.traffic", second["message"])

    def test_failed_write_is_a_500(self):
        # The scheduler shows the job as failed.
        summary = {**SUMMARY, "ok": False, "failed": 1, "errors": ["261110/A.traffic: OSError: HTTP 503"]}
        self.answers = [summary]
        status, content_type, body = self.request("POST", "/")
        self.assertEqual((status, content_type), (500, "application/json"))
        self.assertEqual(json.loads(body), summary)

    def test_exception_is_a_500_and_the_server_goes_on(self):
        self.answers = [RuntimeError("bug"), SUMMARY, {"not": object()}, SUMMARY]
        with self.assertLogs("traffic_server", "ERROR") as logs:
            status, content_type, body = self.request("POST", "/")
        self.assertEqual((status, content_type), (500, "application/json"))
        self.assertEqual(json.loads(body), {"ok": False, "error": "RuntimeError: bug"})
        # With the traceback, for the one who has to find the bug.
        self.assertIsNotNone(logs.records[0].exc_info)
        self.assertEqual(json.loads(self.out.getvalue().splitlines()[0])["severity"], "ERROR")

        self.assertEqual(self.request("POST", "/")[0], 200)
        # A summary that is not JSON is a bug like any other.
        with self.assertLogs("traffic_server", "ERROR"):
            self.assertEqual(self.request("POST", "/")[0], 500)
        self.assertEqual(self.request("POST", "/")[0], 200)
        self.assertEqual(self.calls, 4)

    def test_log_line_tells_of_the_crowd(self):
        with_crowd = json.loads(service._log_line({**SUMMARY, "regions": 2, "crowd_age": 15, "crowd_runs": 12}))
        self.assertEqual(
            with_crowd["message"], "Cycle: 2 stations with a speed, 1 of 2 files changed, 0 failed, 12 crowd stretches"
        )
        self.assertEqual((with_crowd["ok"], with_crowd["severity"], with_crowd["crowd_runs"]), (True, "INFO", 12))
        without = json.loads(service._log_line({**SUMMARY, "regions": 2, "crowd_age": None, "crowd_runs": 0}))
        self.assertEqual(
            without["message"], "Cycle: 2 stations with a speed, 1 of 2 files changed, 0 failed, no crowd state"
        )
        self.assertTrue(without["ok"])
        quiet = json.loads(service._log_line({**SUMMARY, "regions": 2, "crowd_age": 40, "crowd_runs": 0}))
        self.assertEqual(quiet["message"], "Cycle: 2 stations with a speed, 1 of 2 files changed, 0 failed")
        # A summary of before, without the crowd, reads as it did.
        self.assertEqual(
            json.loads(service._log_line({**SUMMARY, "regions": 2}))["message"],
            "Cycle: 2 stations with a speed, 1 of 2 files changed, 0 failed",
        )

    def test_log_line_tells_of_the_estimated_stations(self):
        line = json.loads(service._log_line({**SUMMARY, "regions": 2, "filled_stations": 163}))
        self.assertEqual(line["message"],
                         "Cycle: 2 stations with a speed, 163 estimated, 1 of 2 files changed, 0 failed")
        self.assertEqual(line["filled_stations"], 163)
        none = json.loads(service._log_line({**SUMMARY, "regions": 2, "filled_stations": 0}))
        self.assertEqual(none["message"], "Cycle: 2 stations with a speed, 1 of 2 files changed, 0 failed")
        self.assertEqual(none["filled_stations"], 0)

    def test_log_line_tells_of_the_incidents(self):
        base = {**SUMMARY, "regions": 2, "crowd_age": 40, "crowd_runs": 0}
        line = json.loads(service._log_line({**base, "incidents": 7, "incidents_error": None, "incidents_placed": 5,
                                             "incidents_closing": 1}))
        self.assertEqual(line["message"], "Cycle: 2 stations with a speed, 1 of 2 files changed, 0 failed, "
                                          "7 incidents (5 placed, 1 closing)")
        self.assertEqual((line["incidents"], line["incidents_error"], line["severity"]), (7, None, "INFO"))
        line = json.loads(service._log_line({**base, "incidents": None, "incidents_error": "StaleFeed",
                                             "incidents_placed": 0, "incidents_closing": 0}))
        self.assertEqual(line["message"], "Cycle: 2 stations with a speed, 1 of 2 files changed, 0 failed, "
                                          "no incidents (StaleFeed)")
        self.assertEqual((line["incidents"], line["incidents_error"], line["severity"]), (None, "StaleFeed", "INFO"))
        line = json.loads(service._log_line({**base, "incidents": 7, "incidents_error": "OSError",
                                             "incidents_placed": 5, "incidents_closing": 1, "incidents_held_s": 80}))
        self.assertEqual(line["message"], "Cycle: 2 stations with a speed, 1 of 2 files changed, 0 failed, "
                                          "7 incidents (5 placed, 1 closing) of the feed of 80 s ago (OSError)")

    def test_get_is_a_health_check(self):
        status, content_type, body = self.request("GET", "/")
        self.assertEqual((status, body), (200, b"ok\n"))
        self.assertTrue(content_type.startswith("text/plain"))
        self.assertEqual(self.request("GET", "/?probe=1")[0], 200)
        self.assertEqual(self.calls, 0)

    def test_other_paths_and_methods(self):
        self.assertEqual(self.request("GET", "/state/samples.json")[0], 404)
        self.assertEqual(self.request("POST", "/run")[0], 404)
        self.assertEqual(self.request("POST", "//evil.invalid/")[0], 404)
        for method in ("PUT", "DELETE", "PATCH", "HEAD", "OPTIONS"):
            with self.subTest(method=method):
                self.assertEqual(self.request(method, "/")[0], 405)
        self.assertEqual(self.calls, 0)
        self.assertEqual(self.out.getvalue(), "")

    def test_request_is_not_echoed(self):
        self.answers = [SUMMARY, RuntimeError("bug")]
        headers = {"Authorization": "Bearer " + SECRET, "Content-Type": "application/octet-stream"}
        with self.assertLogs("traffic_server", "DEBUG") as logs:
            status, _, body = self.request("POST", "/", body=b"BODY-" + SECRET.encode(), headers=headers)
            self.assertEqual(status, 200)
            self.assertNotIn(SECRET.encode(), body)
            status, _, body = self.request("POST", "/", body=b"BODY-" + SECRET.encode(), headers=headers)
            self.assertEqual(status, 500)
            self.assertNotIn(SECRET.encode(), body)
            self.request("GET", "/nothing", headers=headers)
        self.assertNotIn(SECRET, self.out.getvalue())
        self.assertNotIn(SECRET, "\n".join(logs.output))

    def test_large_body_is_refused(self):
        status, _, _ = self.request("POST", "/", headers={"Content-Length": str(service.MAX_BODY + 1)})
        self.assertEqual(status, 413)
        self.assertEqual(self.request("POST", "/", headers={"Content-Length": "many"})[0], 400)
        self.assertEqual(self.calls, 0)

    def test_port_from_the_environment(self):
        self.assertEqual(service.port_from({}), 8080)
        self.assertEqual(service.port_from({"PORT": "9000"}), 9000)


if __name__ == "__main__":
    unittest.main()
