import argparse
import contextlib
import http.client
import io
import json
import logging
import re
import select
import socket
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from traffic_server import __main__ as main
from traffic_server import crowd, report_server, roads_index, storage

R = "US_Minnesota_Minneapolis"
V = 261110
T0 = 1795881600
FID = 48213
INDEX = json.dumps({"version": 1, "roads": [[FID, 20, 1, 1]]}).encode()
REPORT = json.dumps({"r": R, "v": V, "f": FID, "a": 4, "b": 9, "d": 0, "g": 1, "t": T0}).encode()
SENDERS = ["203.0.113.7", "198.51.100.23", "2001:db8::42"]


def clock():
    return T0


def manifest(*pairs):
    return roads_index.build_manifest(pairs)


class CountingStore(storage.MemoryStore):
    def __init__(self):
        super().__init__()
        self.reads = []

    def read(self, name):
        self.reads.append(name)
        return super().read(name)


class FailingStore(storage.MemoryStore):
    def read(self, name):
        raise OSError("HTTP 503")

    def write(self, name, data, content_type, cache_control):
        raise OSError("HTTP 503")


class ServerTest(unittest.TestCase):
    trust_forwarded = False

    def setUp(self):
        self.store = storage.MemoryStore()
        self.store.write(roads_index.name(V, R), INDEX, "application/json", "no-store")
        self.store.write(roads_index.MANIFEST_NAME, manifest((V, R)), "application/json", "no-store")
        self.roads = report_server.Roads(self.store, clock)
        self.aggregator = crowd.Aggregator(self.roads, k=3, random_bytes=lambda n: b"\0" * n)
        self.server = report_server.make_server(
            "127.0.0.1", 0, self.aggregator, clock, self.trust_forwarded, self.roads)
        self.thread = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.01})
        self.thread.start()
        self.addCleanup(self.stop)

    def stop(self):
        self.server.shutdown()
        self.thread.join()
        self.server.server_close()

    def request(self, method, path, body=None, headers=None):
        connection = http.client.HTTPConnection("127.0.0.1", self.server.server_address[1], timeout=10)
        try:
            connection.request(method, path, body=body, headers=headers or {})
            response = connection.getresponse()
            return response.status, dict(response.getheaders()), response.read()
        finally:
            connection.close()

    def raw(self, data: bytes) -> bytes:
        with socket.create_connection(("127.0.0.1", self.server.server_address[1]), timeout=10) as s:
            s.sendall(data)
            s.shutdown(socket.SHUT_WR)
            answer = b""
            while True:
                try:
                    block = s.recv(4096)
                except ConnectionResetError:  # the server closed with data of ours unread
                    return answer
                if not block:
                    return answer
                answer += block

    def jams(self):
        store = storage.MemoryStore()
        report_server.write_state(self.aggregator, store, T0, self.server.lock)
        return json.loads(store.objects[crowd.STATE_NAME])["regions"]


class ReportTest(ServerTest):
    def test_valid_report(self):
        status, headers, body = self.request("POST", "/report", REPORT)
        self.assertEqual((status, body), (204, b""))
        self.assertEqual(headers["Server"], "traffic-reports")

    def test_unused_report_is_204(self):
        unknown = json.dumps({"r": "Nowhere", "v": V, "f": 1, "a": 0, "b": 0, "d": 0, "g": 1, "t": T0}).encode()
        self.assertEqual(self.request("POST", "/report", unknown)[::2], (204, b""))

    def test_malformed(self):
        for body in [b"", b"{", b"[]", REPORT[:-1], REPORT.replace(b'"g": 1', b'"g": 9')]:
            status, headers, answer = self.request("POST", "/report", body)
            self.assertEqual((status, answer, headers["Content-Length"]), (400, b"", "0"), body)

    def test_too_large(self):
        body = REPORT + b" " * (crowd.MAX_BODY + 1 - len(REPORT))
        self.assertEqual(len(body), 513)
        self.assertEqual(self.request("POST", "/report", body)[::2], (400, b""))

    def test_largest(self):
        body = REPORT + b" " * (crowd.MAX_BODY - len(REPORT))
        self.assertEqual(self.request("POST", "/report", body)[::2], (204, b""))

    def test_content_length_required_and_plain(self):
        start = b"POST /report HTTP/1.1\r\nHost: x\r\n"
        for headers in [b"", b"Content-Length: +5\r\n", b"Content-Length: -1\r\n", b"Content-Length: 1e2\r\n",
                        b"Content-Length: 5\r\nContent-Length: 5\r\n", b"Content-Length: \xd9\xa1\r\n",
                        b"Transfer-Encoding: chunked\r\n", b"Content-Length: 99999999999999999999\r\n"]:
            answer = self.raw(start + headers + b"\r\n" + REPORT)
            self.assertTrue(answer.startswith(b"HTTP/1.0 400 "), (headers, answer))
            self.assertIn(b"\r\nContent-Length: 0\r\n", answer)
            self.assertTrue(answer.endswith(b"\r\n\r\n"), answer)

    def test_exact_body_is_read(self):
        start = b"POST /report HTTP/1.1\r\nHost: x\r\nContent-Length: %d\r\n\r\n" % len(REPORT)
        answer = self.raw(start + REPORT + b"junk")
        self.assertTrue(answer.startswith(b"HTTP/1.0 204 "), answer)

    def test_other_paths_and_methods(self):
        self.assertIn(self.request("GET", "/report")[0], (404, 405))
        self.assertEqual(self.request("POST", "/", REPORT)[0], 404)
        self.assertEqual(self.request("POST", "/report/x", REPORT)[0], 404)
        self.assertEqual(self.request("PUT", "/report", REPORT)[0], 405)
        self.assertIn(self.request("BREW", "/report", REPORT)[0], (404, 405))
        for method, path in [("GET", "/report"), ("GET", "/x"), ("BREW", "/report")]:
            status, headers, body = self.request(method, path)
            self.assertEqual((body, headers["Content-Length"], headers["Server"]), (b"", "0", "traffic-reports"))

    def test_unknown_method_has_allow(self):
        self.assertEqual(self.request("BREW", "/report")[1].get("Allow"), "POST")
        self.assertEqual(self.request("BREW", "/healthz")[1].get("Allow"), "GET")
        self.assertEqual(self.request("PUT", "/report")[1].get("Allow"), "POST")

    def test_bad_request_line(self):
        answer = self.raw(b"GARBAGE\r\n\r\n")
        self.assertTrue(answer.startswith(b"HTTP/1.0 400 "), answer)
        self.assertTrue(answer.endswith(b"\r\n\r\n"), answer)

    def test_queue_for_bursts(self):
        self.assertEqual(report_server.ReportServer.request_queue_size, 128)

    def test_healthz(self):
        status, headers, body = self.request("GET", "/healthz")
        self.assertEqual((status, body, headers["Content-Length"]), (200, b"", "0"))

    def test_without_trust_one_sender(self):
        for sender in SENDERS:
            self.assertEqual(self.request("POST", "/report", REPORT, {"X-Forwarded-For": sender})[0], 204)
        self.assertEqual(self.jams(), {})

    def test_nothing_is_written_by_a_request(self):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err), self.assertNoLogs(level="DEBUG"):
            self.request("POST", "/report", REPORT, {"X-Forwarded-For": SENDERS[0]})
            self.request("POST", "/report", b"{")
            self.request("GET", "/nope?who=" + SENDERS[0])
            self.request("BREW", "/report")
            self.raw(b"GARBAGE\r\n\r\n")
            self.raw(b"GET /" + b"x" * 70000 + b" HTTP/1.1\r\n\r\n")
            self.raw(b"POST /report HTTP/1.1\r\nContent-Length: 400\r\n\r\n{")  # ends early
        self.assertEqual((out.getvalue(), err.getvalue()), ("", ""))

    def test_handle_error_says_nothing_of_the_peer(self):
        err = io.StringIO()
        with contextlib.redirect_stderr(err), self.assertLogs("traffic_server", "WARNING") as logs:
            try:
                raise ConnectionResetError("reset")
            except ConnectionResetError:
                self.server.handle_error(None, ("203.0.113.7", 54321))
        self.assertEqual(err.getvalue(), "")
        self.assertNotIn("203.0.113.7", "\n".join(logs.output))
        self.assertNotIn("54321", "\n".join(logs.output))
        self.assertTrue(all(r.exc_info is None for r in logs.records))

    def test_aggregator_failure_is_500(self):
        with mock.patch.object(self.aggregator, "add", side_effect=RuntimeError("bug 203.0.113.7")):
            with self.assertLogs("traffic_server", "ERROR") as logs:
                status, _, body = self.request("POST", "/report", REPORT)
        self.assertEqual((status, body), (500, b""))
        self.assertNotIn("203.0.113.7", "\n".join(logs.output))

    def test_index_is_read_without_the_lock(self):
        held = []
        read = self.store.read

        def checked(name):
            held.append(self.server.lock.locked())
            return read(name)

        with mock.patch.object(self.store, "read", side_effect=checked):
            self.assertEqual(self.request("POST", "/report", REPORT)[0], 204)
        self.assertEqual(held, [False])

    def test_rate_limit(self):
        statuses = [self.request("POST", "/report", REPORT)[0] for _ in range(crowd.RATE_LIMIT + 1)]
        self.assertEqual(statuses, [204] * crowd.RATE_LIMIT + [429])


class TrustedTest(ServerTest):
    trust_forwarded = True

    def test_three_forwarded_senders_make_a_jam(self):
        for sender in SENDERS:
            headers = {"X-Forwarded-For": "10.0.0.1, " + sender}
            self.assertEqual(self.request("POST", "/report", REPORT, headers)[0], 204)
        self.assertEqual(self.jams(), {f"{V}/{R}": [[FID, 4, 6, 0, 1]]})

    def test_one_ipv6_64_is_one_sender(self):
        for sender in ["2001:db8:1:2::1", "2001:db8:1:2:aaaa::7", "2001:db8:1:2:ffff:ffff:ffff:ffff"]:
            self.assertEqual(self.request("POST", "/report", REPORT, {"X-Forwarded-For": sender})[0], 204)
        self.assertEqual(self.jams(), {})

    def test_spellings_of_one_address_are_one_sender(self):
        for sender in ["2001:db8::42", "2001:0db8:0000:0000:0000:0000:0000:0042", "198.51.100.23",
                       "::ffff:198.51.100.23"]:
            self.assertEqual(self.request("POST", "/report", REPORT, {"X-Forwarded-For": sender})[0], 204)
        self.assertEqual(self.jams(), {})

    def test_without_header_the_peer(self):
        for _ in range(3):
            self.request("POST", "/report", REPORT)
        self.request("POST", "/report", REPORT, {"X-Forwarded-For": " "})
        self.assertEqual(self.jams(), {})


class SenderAddressTest(unittest.TestCase):
    def test_trusted_loopback(self):
        f = report_server.sender_address
        self.assertEqual(f("127.0.0.1", ["1.1.1.1, 203.0.113.7 "], True), "203.0.113.7")
        self.assertEqual(f("127.8.9.1", ["9.9.9.9", "1.1.1.1,203.0.113.7"], True), "203.0.113.7")
        self.assertEqual(f("::1", ["2001:db8::42"], True), "2001:db8::/64")
        self.assertEqual(f("127.0.0.1", [], True), "127.0.0.1")
        self.assertEqual(f("127.0.0.1", [""], True), "127.0.0.1")
        self.assertEqual(f("127.0.0.1", ["1.1.1.1, "], True), "127.0.0.1")

    def test_ignored(self):
        f = report_server.sender_address
        self.assertEqual(f("198.51.100.1", ["203.0.113.7"], True), "198.51.100.1")
        self.assertEqual(f("::ffff:127.0.0.1", ["203.0.113.7"], True), "127.0.0.1")
        self.assertEqual(f("10.0.0.1", ["203.0.113.7"], True), "10.0.0.1")
        self.assertEqual(f("127.0.0.1", ["203.0.113.7"], False), "127.0.0.1")
        self.assertEqual(f("not an address", ["203.0.113.7"], True), "not an address")

    def test_canonical(self):
        f = report_server.sender_address
        for entry, expected in [
            ("203.0.113.7", "203.0.113.7"),
            ("::ffff:1.2.3.4", "1.2.3.4"),
            ("::FFFF:0102:0304", "1.2.3.4"),
            ("2001:db8:1:2::1", "2001:db8:1:2::/64"),
            ("2001:DB8:1:2:aaaa:bbbb:cccc:dddd", "2001:db8:1:2::/64"),
            ("2001:0db8:0001:0002:0000:0000:0000:0001", "2001:db8:1:2::/64"),
            ("fe80::1%eth0", "fe80::/64"),
        ]:
            with self.subTest(entry=entry):
                self.assertEqual(f("127.0.0.1", [entry], True), expected)

    def test_garbage_falls_back_to_the_peer(self):
        f = report_server.sender_address
        for entry in ["unknown", "203.0.113.7:443", "[2001:db8::1]", "1.2.3", "2001:db8::1/64", "%eth0"]:
            with self.subTest(entry=entry):
                self.assertEqual(f("127.0.0.1", [entry], True), "127.0.0.1")
        self.assertEqual(f("::1", ["garbage"], True), "::/64")
        self.assertEqual(f("2001:db8:1:2::9", ["203.0.113.7"], True), "2001:db8:1:2::/64")


class TimeoutTest(unittest.TestCase):
    def test_silent_client_is_dropped(self):
        aggregator = crowd.Aggregator(lambda v, r: None)
        with mock.patch.object(report_server, "REQUEST_TIMEOUT_S", 0.2):
            server = report_server.make_server("127.0.0.1", 0, aggregator, clock, False)
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01})
        thread.start()
        try:
            with socket.create_connection(("127.0.0.1", server.server_address[1]), timeout=5) as s:
                s.sendall(b"POST /report HTTP/1.1\r\n")
                started = time.monotonic()
                self.assertEqual(s.recv(100), b"")  # closed by the server, without an answer
                self.assertLess(time.monotonic() - started, 4)
        finally:
            server.shutdown()
            thread.join()
            server.server_close()


class LimitsTest(unittest.TestCase):
    """With real sockets: the workers are bounded, and so are the time and the bytes of a request."""

    def start(self, max_workers=2, timeout_s=0.5):
        self.aggregator = crowd.Aggregator(lambda v, r: None)
        with mock.patch.object(report_server, "MAX_WORKERS", max_workers), \
                mock.patch.object(report_server, "REQUEST_TIMEOUT_S", timeout_s):
            self.server = report_server.make_server("127.0.0.1", 0, self.aggregator, clock, False)
        thread = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.01})
        thread.start()

        def stop():
            self.server.shutdown()
            thread.join()
            self.server.server_close()

        self.addCleanup(stop)

    def test_the_reads_leave_the_socket_timeout_as_they_found_it(self):
        # The answer is written with the handler's timeout, not with what was left of the request's deadline.
        a, b = socket.socketpair()
        self.addCleanup(a.close)
        self.addCleanup(b.close)
        a.settimeout(5)
        reader = report_server._BoundedReader(a, time.monotonic() + 1, 100)
        b.sendall(b"abc")
        self.assertEqual(reader.read(10), b"abc")
        self.assertEqual(a.gettimeout(), 5)

    def test_more_workers_than_caddy_opens_connections(self):
        # A worker is free only after its socket is closed, and Caddy may open its next connection as soon as it has
        # the answer: with as many workers as Caddy's connections, that one would be answered 503 under full load.
        caddyfile = (Path(report_server.__file__).parent / "deploy" / "gce" / "Caddyfile").read_text()
        connections = int(re.search(r"^\s*max_conns_per_host (\d+)$", caddyfile, re.M).group(1))
        self.assertGreaterEqual(report_server.MAX_WORKERS, connections + 8)

    def connect(self):
        s = socket.create_connection(("127.0.0.1", self.server.server_address[1]), timeout=5)
        self.addCleanup(s.close)
        return s

    def post(self, body=b"{}"):
        connection = http.client.HTTPConnection("127.0.0.1", self.server.server_address[1], timeout=5)
        try:
            connection.request("POST", "/report", body=body)
            return connection.getresponse().status
        finally:
            connection.close()

    def test_a_connection_beyond_the_workers_is_refused_at_once_and_an_honest_one_served_after(self):
        self.start(max_workers=2, timeout_s=0.5)
        held = [self.connect() for _ in range(2)]
        for s in held:
            s.sendall(b"POST /report HTTP/1.1\r\n")
        time.sleep(0.1)
        extra = self.connect()
        started = time.monotonic()
        answer = extra.recv(200)
        self.assertTrue(answer.startswith(b"HTTP/1.1 503 "), answer)
        self.assertIn(b"\r\nContent-Length: 0\r\n", answer)
        self.assertLess(time.monotonic() - started, 0.4)
        for s in held:  # cut at the deadline, without an answer
            self.assertEqual(s.recv(100), b"")
        self.assertEqual(self.post(), 400)

    def test_a_dripping_client_is_cut_at_the_deadline(self):
        self.start(timeout_s=0.5)
        s = self.connect()
        s.sendall(b"POST /report HTTP/1.1\r\nX-Slow: ")
        started = time.monotonic()
        closed_after = None
        while time.monotonic() - started < 3:
            try:
                s.sendall(b"a")
            except (BrokenPipeError, ConnectionResetError):
                closed_after = time.monotonic() - started
                break
            readable, _, _ = select.select([s], [], [], 0.1)
            if readable:
                self.assertEqual(s.recv(100), b"")
                closed_after = time.monotonic() - started
                break
        self.assertIsNotNone(closed_after)
        self.assertLess(closed_after, 1.5)

    def test_headers_beyond_the_cap_are_not_read(self):
        # The stdlib alone reads 100 headers of 64 KiB each.
        self.start()
        s = self.connect()
        header = b"".join(b"X-Pad-%d: %s\r\n" % (i, b"p" * 2000) for i in range(60))
        self.assertGreater(len(header), report_server.MAX_REQUEST_BYTES)
        try:
            s.sendall(b"POST /report HTTP/1.1\r\n" + header + b"Content-Length: 2\r\n\r\n{}")
        except (BrokenPipeError, ConnectionResetError):
            pass
        self.assertTrue(s.recv(100).startswith(b"HTTP/1.0 431 "))
        self.assertEqual(self.post(), 400)


class RoadsTest(unittest.TestCase):
    def setUp(self):
        self.now = T0
        self.store = CountingStore()
        self.store.objects[roads_index.name(V, R)] = INDEX
        self.store.objects[roads_index.MANIFEST_NAME] = manifest((V, R))
        self.roads = report_server.Roads(self.store, lambda: self.now)

    def reads(self, name=None):
        return [n for n in self.store.reads if n != roads_index.MANIFEST_NAME] if name is None else \
            self.store.reads.count(name)

    def test_manifest_read_at_start(self):
        self.assertEqual(self.store.reads, [roads_index.MANIFEST_NAME])

    def test_read_once(self):
        first = self.roads(V, R)
        self.assertEqual(first.get(FID), (20, True, True))
        self.now += 10 * report_server.INDEX_RETRY_S
        self.assertIs(self.roads(V, R), first)
        self.assertEqual(self.reads(), [roads_index.name(V, R)])

    def test_unlisted_costs_nothing(self):
        self.store.objects[roads_index.name(V, "Unlisted")] = INDEX
        self.assertIsNone(self.roads(V, "Unlisted"))
        self.assertIsNone(self.roads(V + 1, R))
        self.assertEqual(self.reads(), [])

    def test_flood_of_made_up_regions(self):
        self.assertEqual((report_server.INDEX_RETRY_S, report_server.MAX_INDEX_ENTRIES), (600, 1000))
        for i in range(1000):
            self.assertIsNone(self.roads(V, f"Made_Up_{i}"))
        self.assertIsNotNone(self.roads(V, R))
        self.assertEqual(self.reads(), [roads_index.name(V, R)])
        for i in range(1000):
            self.roads(V, f"Made_Up_{i}")
        self.now += report_server.INDEX_RETRY_S + 1
        for i in range(1000):
            self.roads(V, f"Made_Up_{i}")
        self.assertEqual(self.reads(), [roads_index.name(V, R)])
        self.assertEqual(self.reads(roads_index.MANIFEST_NAME), 2)
        self.assertEqual(len(self.roads._found), 1)

    def test_manifest_read_again(self):
        self.now += report_server.INDEX_RETRY_S - 1
        self.assertIsNotNone(self.roads(V, R))
        self.assertEqual(self.reads(roads_index.MANIFEST_NAME), 1)
        self.store.objects[roads_index.name(V, "New")] = INDEX
        self.store.objects[roads_index.MANIFEST_NAME] = manifest((V, "New"))
        self.assertIsNone(self.roads(V, "New"))
        self.now += 1
        self.assertIsNotNone(self.roads(V, "New"))
        self.assertEqual(self.reads(roads_index.MANIFEST_NAME), 2)
        self.assertIsNone(self.roads(V, R))  # no longer listed
        self.assertNotIn((V, R), self.roads._found)

    def test_listed_but_missing_is_retried(self):
        self.store.objects[roads_index.MANIFEST_NAME] = manifest((V, R), (V, "Later"))
        roads = report_server.Roads(self.store, lambda: self.now)
        self.assertIsNone(roads(V, "Later"))
        self.now += report_server.INDEX_RETRY_S - 1
        self.assertIsNone(roads(V, "Later"))
        self.assertEqual(self.reads(roads_index.name(V, "Later")), 1)
        self.store.objects[roads_index.name(V, "Later")] = INDEX
        self.now += 1
        self.assertIsNotNone(roads(V, "Later"))
        self.assertEqual(self.reads(roads_index.name(V, "Later")), 2)

    def test_malformed_and_unreadable_are_none(self):
        self.store.objects[roads_index.MANIFEST_NAME] = manifest((V, R), (V, "Bad"))
        self.store.objects[roads_index.name(V, "Bad")] = b"{"
        roads = report_server.Roads(self.store, lambda: self.now)
        with self.assertLogs("traffic_server", "WARNING"):
            self.assertIsNone(roads(V, "Bad"))
        self.assertIsNone(roads(V, "Bad"))
        self.assertEqual(self.reads(roads_index.name(V, "Bad")), 1)

    def test_failed_index_read_logs_only_the_type(self):
        class Failing(CountingStore):
            def read(self, name):
                if name == roads_index.MANIFEST_NAME:
                    return manifest((V, "Secret_Region"))
                raise OSError("HTTP 503 for roads/261110/Secret_Region.reportable.json")

        roads = report_server.Roads(Failing(), lambda: self.now)
        with self.assertLogs("traffic_server", "WARNING") as logs:
            self.assertIsNone(roads(V, "Secret_Region"))
        output = "\n".join(logs.output)
        self.assertNotIn("Secret_Region", output)
        self.assertNotIn(str(V), output)
        self.assertIn("OSError", output)

    def test_malformed_index_logs_nothing_of_the_report(self):
        self.store.objects[roads_index.MANIFEST_NAME] = manifest((V, "Bad_Region"))
        self.store.objects[roads_index.name(V, "Bad_Region")] = b"{"
        roads = report_server.Roads(self.store, lambda: self.now)
        with self.assertLogs("traffic_server", "WARNING") as logs:
            self.assertIsNone(roads(V, "Bad_Region"))
        output = "\n".join(logs.output)
        self.assertNotIn("Bad_Region", output)
        self.assertNotIn(str(V), output)

    def test_missing_or_malformed_manifest_is_no_regions(self):
        del self.store.objects[roads_index.MANIFEST_NAME]
        with self.assertLogs("traffic_server", "WARNING") as logs:
            roads = report_server.Roads(self.store, lambda: self.now)
            self.assertIsNone(roads(V, R))
            for _ in range(3):  # the same condition is logged once
                self.now += report_server.INDEX_RETRY_S
                self.assertIsNone(roads(V, R))
            self.store.objects[roads_index.MANIFEST_NAME] = b"{"
            self.now += report_server.INDEX_RETRY_S
            self.assertIsNone(roads(V, R))
            self.now += report_server.INDEX_RETRY_S
            self.assertIsNone(roads(V, R))
        self.assertEqual(len(logs.output), 2, logs.output)
        self.assertNotIn("{", "\n".join(logs.output))
        self.assertEqual(self.reads(), [])
        self.store.objects[roads_index.MANIFEST_NAME] = manifest((V, R))
        self.now += report_server.INDEX_RETRY_S
        with self.assertLogs("traffic_server", "INFO"):
            self.assertIsNotNone(roads(V, R))

    def test_unreadable_manifest_is_no_regions_and_retried(self):
        class Flaky(CountingStore):
            fail = True

            def read(self, name):
                if self.fail:
                    raise OSError("HTTP 503 roads/manifest.json")
                return super().read(name)

        store = Flaky()
        store.objects.update(self.store.objects)
        with self.assertLogs("traffic_server", "WARNING") as logs:
            roads = report_server.Roads(store, lambda: self.now)
        self.assertEqual(logs.output,
                         ["WARNING:traffic_server.report_server:The road manifest could not be read: OSError"])
        self.assertIsNone(roads(V, R))
        store.fail = False
        self.now += report_server.INDEX_RETRY_S
        self.assertIsNotNone(roads(V, R))

    def test_larger_manifest_is_refused(self):
        with mock.patch.object(report_server, "MAX_INDEX_ENTRIES", 5):
            self.store.objects[roads_index.MANIFEST_NAME] = manifest(*[(V, f"X{i}") for i in range(5)], (V, R))
            with self.assertLogs("traffic_server", "WARNING"):
                roads = report_server.Roads(self.store, lambda: self.now)
            self.assertIsNone(roads(V, R))
            self.store.objects[roads_index.MANIFEST_NAME] = manifest(*[(V, f"X{i}") for i in range(4)], (V, R))
            self.now += report_server.INDEX_RETRY_S
            with self.assertLogs("traffic_server", "INFO"):
                self.assertIsNotNone(roads(V, R))

    def test_clock_going_back_reads_the_manifest_again(self):
        self.store.objects[roads_index.MANIFEST_NAME] = manifest((V, "New"))
        self.now -= 1
        self.roads(V, R)
        self.assertEqual(self.reads(roads_index.MANIFEST_NAME), 2)


class StateTest(unittest.TestCase):
    def test_write_state(self):
        aggregator = crowd.Aggregator(lambda v, r: None)
        store = storage.MemoryStore()
        report_server.write_state(aggregator, store, T0, threading.Lock())
        self.assertEqual(store.objects[crowd.STATE_NAME], b'{"version":1,"made":%d,"regions":{}}' % T0)
        self.assertEqual(store.metadata[crowd.STATE_NAME], ("application/json", "no-store"))
        self.assertEqual((crowd.STATE_NAME, report_server.STATE_INTERVAL_S), ("crowd/state.json", 60))

    def test_failed_write_does_not_raise(self):
        aggregator = crowd.Aggregator(lambda v, r: None)
        with self.assertLogs("traffic_server", "WARNING") as logs:
            report_server.write_state(aggregator, FailingStore(), T0, threading.Lock())
        self.assertIn("HTTP 503", logs.output[0])

    def test_failed_state_logs_only_the_type(self):
        aggregator = crowd.Aggregator(lambda v, r: None)
        with mock.patch.object(aggregator, "state", side_effect=KeyError("hash-of-a-sender")):
            with self.assertLogs("traffic_server", "ERROR") as logs:
                report_server.write_state(aggregator, storage.MemoryStore(), T0, threading.Lock())
        self.assertNotIn("hash-of-a-sender", "\n".join(logs.output))
        self.assertIn("KeyError", logs.output[0])

    def run_server(self, store, stop_after_writes):
        aggregator = crowd.Aggregator(lambda v, r: None)
        server = report_server.make_server("127.0.0.1", 0, aggregator, clock, False)
        stop = threading.Event()
        writes = []
        real = report_server.write_state

        def counted(*args):
            real(*args)
            writes.append(1)
            if len(writes) >= stop_after_writes:
                stop.set()

        with mock.patch.object(report_server, "STATE_INTERVAL_S", 0.01), \
                mock.patch.object(report_server, "write_state", side_effect=counted):
            thread = threading.Thread(target=report_server.run, args=(server, aggregator, store, clock, stop))
            thread.start()
            thread.join(10)
        self.assertFalse(thread.is_alive())
        return server

    def test_run_writes_and_stops(self):
        store = storage.MemoryStore()
        server = self.run_server(store, 3)
        self.assertGreaterEqual(store.writes.count(crowd.STATE_NAME), 3)
        self.assertEqual(server.socket.fileno(), -1)  # closed

    def test_run_goes_on_after_failed_writes(self):
        with self.assertLogs("traffic_server", "WARNING"):
            self.run_server(FailingStore(), 3)

    def test_no_state_once_the_server_is_dead(self):
        aggregator = crowd.Aggregator(lambda v, r: None)
        server = report_server.make_server("127.0.0.1", 0, aggregator, clock, False)
        died = threading.Event()

        def dead_serve_forever(poll_interval=0.5):
            died.set()
            raise RuntimeError("the serving thread died")

        store = storage.MemoryStore()
        stop = threading.Event()
        err = io.StringIO()
        with mock.patch.object(server, "serve_forever", side_effect=dead_serve_forever), \
                mock.patch.object(report_server, "STATE_INTERVAL_S", 0.01), contextlib.redirect_stderr(err), \
                self.assertLogs("traffic_server", "ERROR") as logs:
            thread = threading.Thread(target=report_server.run, args=(server, aggregator, store, clock, stop))
            thread.start()
            thread.join(5)
            alive = thread.is_alive()
            stop.set()
            thread.join(5)
        self.assertFalse(alive)  # run ends by itself
        self.assertTrue(died.is_set())
        self.assertEqual(store.writes, [])
        self.assertEqual(len([r for r in logs.records if r.levelno >= logging.ERROR]), 1)

    def test_totals_once_an_interval(self):
        aggregator = crowd.Aggregator(lambda v, r: None, random_bytes=lambda n: b"\0" * n)
        aggregator.add("203.0.113.7", crowd.parse_report(REPORT), T0)
        now = [T0]

        def ticking():
            now[0] += 1
            return now[0]

        server = report_server.make_server("127.0.0.1", 0, aggregator, ticking, False)
        stop = threading.Event()
        writes = []

        def counted(*args):
            writes.append(1)
            if len(writes) >= 25:
                stop.set()

        with mock.patch.object(report_server, "STATE_INTERVAL_S", 0.001), \
                mock.patch.object(report_server, "TOTALS_INTERVAL_S", 20), \
                mock.patch.object(report_server, "write_state", side_effect=counted), \
                self.assertLogs("traffic_server", "INFO") as logs:
            report_server.run(server, aggregator, storage.MemoryStore(), ticking, stop)
        lines = [r.getMessage() for r in logs.records if r.getMessage().startswith("Totals")]
        self.assertEqual(len(lines), 2, lines)  # 25 cycles of two clock ticks: after the 10th and the 20th
        self.assertEqual(lines[0], "Totals since the last line: 1 reports taken, 0 used, 0 answered 429, 1 for an "
                                   "unknown region or map version, 0 unused for other reasons; now 0 evidence "
                                   "entries, 0 senders with evidence, 1 senders rate counted")
        self.assertTrue(lines[1].startswith("Totals since the last line: 0 reports taken, "), lines[1])
        self.assertNotIn("203.0.113.7", "\n".join(logs.output))
        self.assertEqual(report_server.TOTALS_INTERVAL_S, 3600)

    def test_nothing_written_on_stop(self):
        aggregator = crowd.Aggregator(lambda v, r: None)
        server = report_server.make_server("127.0.0.1", 0, aggregator, clock, False)
        store = storage.MemoryStore()
        stop = threading.Event()
        stop.set()
        report_server.run(server, aggregator, store, clock, stop)
        self.assertEqual(store.writes, [])


class CommandTest(unittest.TestCase):
    def args(self, **changes):
        values = dict(private_bucket=None, state_dir=None, host="127.0.0.1", port=0, trust_forwarded=False, k=3)
        values.update(changes)
        return argparse.Namespace(**values)

    def test_needs_one_store(self):
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            self.assertEqual(main.cmd_reports(self.args()), 2)
            self.assertEqual(main.cmd_reports(self.args(private_bucket="b", state_dir="/tmp/x")), 2)
            self.assertEqual(main.cmd_reports(self.args(state_dir="/tmp/x", k=0)), 2)


if __name__ == "__main__":
    unittest.main()
