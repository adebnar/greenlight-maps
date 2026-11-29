import argparse
import gzip
import http.client
import io
import json
import os
import signal
import socket
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.error
import urllib.request
from unittest import mock

from traffic_server import __main__ as main
from traffic_server import matcher, mndot, roads_index, storage
from traffic_server import traffic_format as tf

TOOLS_PYTHON = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
URL = "https://feed.invalid/stat_sample.xml.gz"
MATCHING = {"S1": matcher.Station(60.0, [(10, 0, 2, False)])}
JAM = [tf.Run(10, 0, 2, False, tf.G2)]


def samples_xml(timestamp: float, speeds) -> bytes:
    t = time.gmtime(timestamp - 6 * 3600)
    stamp = "Fri %s %d %02d:%02d:%02d CST %d" % (mndot._MONTHS[t.tm_mon - 1], t.tm_mday, t.tm_hour, t.tm_min, t.tm_sec, t.tm_year)
    rows = "".join(f"<sample sensor='{k}' speed='{v}'/>" for k, v in speeds.items())
    return f"<traffic_sample time_stamp='{stamp}' period='30'>{rows}</traffic_sample>".encode()


class FakeResponse:
    def __init__(self, body=b"", error=None, etag=None):
        self._body, self._error = body, error
        self.headers = {"ETag": etag} if etag else {}

    def read(self, amount=-1):
        if self._error:
            raise self._error
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


def urlopen(result):
    """Stands for urllib.request.urlopen: no test touches the network."""
    return mock.patch.object(main.urllib.request, "urlopen", side_effect=result if isinstance(result, Exception) else [result])


class ReadTest(unittest.TestCase):
    def test_download(self):
        with urlopen(FakeResponse(gzip.compress(b"<x/>"), etag='"1"')) as opened:
            self.assertEqual(main._read(URL, '"0"'), (b"<x/>", '"1"'))
        self.assertEqual(opened.call_args[0][0].get_header("If-none-match"), '"0"')

    def test_not_modified(self):
        with urlopen(urllib.error.HTTPError(URL, 304, "Not Modified", {}, None)):
            self.assertEqual(main._read(URL, '"0"'), (None, '"0"'))

    def test_broken_connection_is_an_oserror(self):
        # None of these is an OSError in http.client, and each of them is an everyday failure of a feed.
        for error in (
            http.client.IncompleteRead(b"half"),
            http.client.BadStatusLine("garbage"),
            http.client.LineTooLong("header line"),
            http.client.HTTPException("anything else"),
        ):
            with self.subTest(error=type(error).__name__):
                with urlopen(FakeResponse(error=error)), self.assertRaises(OSError):
                    main._read(URL)
                with urlopen(error), self.assertRaises(OSError):
                    main._read(URL)

    def test_truncated_gzip_is_a_valueerror(self):
        packed = gzip.compress(b"<traffic_sample>" + os.urandom(4096))
        with urlopen(FakeResponse(packed[: len(packed) // 2])), self.assertRaises(ValueError):
            main._read(URL)

    def test_corrupt_gzip_is_a_valueerror(self):
        packed = bytearray(gzip.compress(b"<traffic_sample>" * 500))
        packed[10:20] = b"\xff" * 10
        with urlopen(FakeResponse(bytes(packed))), self.assertRaises((ValueError, OSError)):
            main._read(URL)

    def test_truncated_gzip_file(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "s.xml.gz")
            with open(path, "wb") as f:
                f.write(gzip.compress(os.urandom(4096))[:1000])
            with self.assertRaises(ValueError):
                main._read(path)

    def test_too_large(self):
        # The feed is a few hundred kilobytes.
        self.assertEqual(main.MAX_DOWNLOAD, 8 << 20)
        with mock.patch.object(main, "MAX_DOWNLOAD", 100):
            with urlopen(FakeResponse(b"x" * 101)), self.assertRaises(ValueError):
                main._read(URL)
            with urlopen(FakeResponse(gzip.compress(b"x" * 101))), self.assertRaises(ValueError):
                main._read(URL)


class SampleReaderTest(unittest.TestCase):
    def test_etag_is_adopted_only_after_the_body_parsed(self):
        good = samples_xml(1795806270, {"S1": 59})
        answers = [(b"<html>Bad gateway</html>", '"bad"'), (good, '"good"'), (None, '"good"')]
        with mock.patch.object(main, "_read", side_effect=answers) as read:
            reader = main.sample_reader(URL)
            with self.assertRaises(ValueError):
                reader()
            self.assertEqual(reader(), (1795806270, {"S1": 59.0}))
            self.assertIsNone(reader())
        # The ETag of the unreadable body is not sent: the server would answer "not modified" for ever.
        self.assertEqual([c[0] for c in read.call_args_list], [(URL, None), (URL, None), (URL, '"good"')])


def publish_args(match, out, samples, once=True, interval=30, crowd_state=None):
    return argparse.Namespace(
        match=match, out=out, samples=samples, interval=interval, window=90, max_age=300, once=once,
        crowd_state=crowd_state,
    )


class PublishCommandTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.match = os.path.join(tmp.name, "match")
        self.out = os.path.join(tmp.name, "www")
        self.samples = os.path.join(tmp.name, "stat_sample.xml")
        os.makedirs(os.path.join(self.match, "261110"))
        with open(os.path.join(self.match, "261110", "R.match.json"), "w") as f:
            f.write(matcher.to_json(MATCHING))
        self.write_samples(samples_xml(time.time() - 30, {"S1": 15}))

    def write_samples(self, data: bytes):
        with open(self.samples, "wb") as f:
            f.write(data)

    def published(self):
        with open(os.path.join(self.out, "261110", "R.traffic"), "rb") as f:
            return tf.decode(f.read())

    def once(self) -> int:
        with self.assertLogs("traffic_server", "INFO"):
            return main.cmd_publish(publish_args(self.match, self.out, self.samples))

    def test_once(self):
        self.assertEqual(self.once(), 0)
        self.assertEqual(self.published(), JAM)

    def test_once_publishes_an_old_file(self):
        # --once is for trying things out with a saved sample.
        self.write_samples(samples_xml(1795806270 - 10 * 365 * 86400, {"S1": 15}))
        self.assertEqual(self.once(), 0)
        self.assertEqual(self.published(), JAM)

    def test_once_leaves_the_files_alone_when_the_feed_fails(self):
        self.assertEqual(self.once(), 0)
        for bad in (b"<html>Service unavailable</html>", gzip.compress(os.urandom(4096))[:1000]):
            with self.subTest(bad=bad[:8]):
                self.write_samples(bad)
                self.assertEqual(self.once(), 1)
                self.assertEqual(self.published(), JAM)
        os.unlink(self.samples)
        self.assertEqual(self.once(), 1)
        self.assertEqual(self.published(), JAM)

    def test_once_fails_when_a_file_cannot_be_written(self):
        os.makedirs(self.out)
        with open(os.path.join(self.out, "261110"), "w"):
            pass
        self.assertEqual(self.once(), 1)

    def test_crowd_state(self):
        crowd_state = os.path.join(os.path.dirname(self.out), "state.json")
        crowd_run = tf.Run(30, 0, 2, False, tf.G1, True)

        def once():
            with self.assertLogs("traffic_server", "INFO"):
                return main.cmd_publish(publish_args(self.match, self.out, self.samples, crowd_state=crowd_state))

        # Missing: no crowd runs, and not a failure.
        self.assertEqual(once(), 0)
        self.assertEqual(self.published(), JAM)
        for made, expected in ((time.time() - 10, JAM + [crowd_run]), (time.time() - 400, JAM)):
            with self.subTest(age=int(time.time() - made)):
                with open(crowd_state, "w") as f:
                    json.dump({"version": 1, "made": int(made), "regions": {"261110/R": [[30, 0, 2, 0, tf.G1]]}}, f)
                self.assertEqual(once(), 0)
                self.assertEqual(self.published(), expected)

    def test_crowd_state_is_read_every_cycle(self):
        crowd_state = os.path.join(os.path.dirname(self.out), "state.json")
        read = main.crowd_reader(crowd_state)
        now = time.time()
        self.assertEqual(read(now), {})
        with open(crowd_state, "w") as f:
            json.dump({"version": 1, "made": int(now), "regions": {"261110/R": [[30, 0, 2, 0, tf.G1]]}}, f)
        self.assertEqual(read(now), {(261110, "R"): [tf.Run(30, 0, 2, False, tf.G1, True)]})
        os.unlink(crowd_state)
        self.assertEqual(read(now), {})
        # Too large to be a state of the report server.
        with open(crowd_state, "wb") as f:
            f.write(b" " * (1 << 20) + b'{"version": 1, "made": %d, "regions": {}}' % int(now))
        with self.assertLogs("traffic_server", "WARNING"):
            self.assertEqual(read(now), {})

    def test_leftover_temporary_files_are_removed_at_start(self):
        os.makedirs(self.out)
        with open(os.path.join(self.out, ".tmp-abc123"), "w"):
            pass
        self.assertEqual(self.once(), 0)
        self.assertNotIn(".tmp-abc123", os.listdir(self.out))

    @unittest.skipIf(os.name == "nt", "POSIX signals")
    def test_signal_leaves_no_traffic_behind(self):
        for signum, code in ((signal.SIGTERM, 0), (signal.SIGINT, 130)):
            with self.subTest(signal=signum):
                proc = subprocess.Popen(
                    [sys.executable, "-m", "traffic_server", "publish", "--match", self.match, "--out", self.out]
                    + ["--samples", self.samples, "--interval", "1"],
                    cwd=TOOLS_PYTHON,
                    stderr=subprocess.DEVNULL,
                )
                try:
                    deadline = time.monotonic() + 20
                    while time.monotonic() < deadline:
                        try:
                            if self.published() == JAM:
                                break
                        except FileNotFoundError:
                            pass
                        time.sleep(0.05)
                    self.assertEqual(self.published(), JAM)
                    proc.send_signal(signum)
                    self.assertEqual(proc.wait(timeout=20), code)
                finally:
                    proc.kill()
                    proc.wait()
                # Without the publisher the jam would stay on the web server for ever.
                self.assertEqual(self.published(), [])


def serve_args(samples, public="public", private="private"):
    return argparse.Namespace(public_bucket=public, private_bucket=private, samples=samples, window=90, max_age=300, port=0)


class ServeCommandTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.samples = os.path.join(tmp.name, "stat_sample.xml")
        with open(self.samples, "wb") as f:
            f.write(samples_xml(time.time() - 30, {"S1": 15}))

    def test_cycle_goes_from_the_feed_to_the_buckets(self):
        stores = {"public": storage.MemoryStore(), "private": storage.MemoryStore()}
        stores["private"].objects["match/261110/R.match.json"] = matcher.to_json(MATCHING).encode()
        with (
            mock.patch.object(main.storage, "GcsStore", side_effect=lambda client, bucket: stores[bucket]),
            mock.patch.object(main.service, "make_server") as make_server,
            mock.patch.object(main.service, "run") as run,
        ):
            self.assertEqual(main.cmd_serve(serve_args(self.samples)), 0)
        run.assert_called_once_with(make_server.return_value)
        port, cycle = make_server.call_args[0]
        self.assertEqual(port, 0)

        with self.assertLogs("traffic_server", "INFO"):
            summary = cycle()
        self.assertEqual((summary["ok"], summary["changed"], summary["stale"]), (True, 1, False))
        self.assertEqual(tf.decode(stores["public"].objects["261110/R.traffic"]), JAM)
        self.assertIn("state/samples.json", stores["private"].objects)

    def test_buckets_are_needed_and_not_the_same(self):
        for public, private in ((None, "private"), ("public", None), ("", ""), ("same", "same")):
            with self.subTest(public=public, private=private):
                with mock.patch.object(main.service, "make_server") as make_server, mock.patch("sys.stderr"):
                    self.assertEqual(main.cmd_serve(serve_args(self.samples, public, private)), 2)
                make_server.assert_not_called()

    @unittest.skipIf(os.name == "nt", "POSIX signals")
    def test_serve_answers_the_health_check_and_stops_on_sigterm(self):
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        # GET / does no work: nothing here asks Google for anything.
        env = dict(os.environ, PORT=str(port), TRAFFIC_PUBLIC_BUCKET="public.invalid", TRAFFIC_PRIVATE_BUCKET="private.invalid")
        proc = subprocess.Popen(
            [sys.executable, "-m", "traffic_server", "serve", "--samples", self.samples],
            cwd=TOOLS_PYTHON,
            env=env,
            stderr=subprocess.DEVNULL,
        )
        try:
            url = f"http://127.0.0.1:{port}/"
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            deadline = time.monotonic() + 20
            body = None
            while body is None and time.monotonic() < deadline:
                try:
                    with opener.open(url, timeout=5) as response:
                        body = response.read()
                except OSError:
                    time.sleep(0.05)
            self.assertEqual(body, b"ok\n")
            proc.send_signal(signal.SIGTERM)
            self.assertEqual(proc.wait(timeout=20), 0)
        finally:
            proc.kill()
            proc.wait()

    def test_serve_without_buckets_does_not_start(self):
        env = {k: v for k, v in os.environ.items() if not k.startswith("TRAFFIC_")}
        proc = subprocess.run(
            [sys.executable, "-m", "traffic_server", "serve"], cwd=TOOLS_PYTHON, env=env, stderr=subprocess.PIPE, timeout=20
        )
        self.assertEqual(proc.returncode, 2)
        self.assertIn(b"TRAFFIC_PUBLIC_BUCKET", proc.stderr)


CONFIG_XML = b"""<tms_config>
<corridor route='I-94' dir='EB'>
<r_node name='n0' n_type='Station' station_id='S1' lon='-93.30' lat='45.0' s_limit='60'/>
<r_node name='n1' n_type='Station' station_id='S2' lon='-93.29' lat='45.0' s_limit='60'/>
<r_node name='n2' n_type='Station' station_id='S3' lon='-93.28' lat='45.0' s_limit='60'/>
<r_node name='n3' n_type='Station' station_id='S4' lon='-93.27' lat='45.0' s_limit='60'/>
</corridor>
</tms_config>"""
ROADS_TSV = "7\t1\ttrunk\t0\tI 94\t45.0,-93.30;45.0,-93.29;45.0,-93.28;45.0,-93.27\n"
# Stands for traffic_tool: writes the roads, or fails, and leaves its arguments behind.
FAKE_TOOL = """#!/bin/sh
echo "$@" >> "$(dirname "$0")/calls"
while [ $# -gt 0 ]; do
  case "$1" in --dump_roads) out="$2";; --mwm) mwm="$2";; esac
  shift
done
[ -f "$mwm" ] || { echo "no map file" >&2; exit 1; }
if grep -q broken "$mwm"; then echo "cannot read the map" >&2; exit 1; fi
printf '%s' '7\t1\ttrunk\t0\tI 94\t45.0,-93.30;45.0,-93.29;45.0,-93.28;45.0,-93.27\n8\t1\tmotorway\t0\tI 35\t46.0,-94.30;46.0,-94.29\n' > "$out"
"""


class StreamResponse(FakeResponse):
    """Read block by block until it is empty, as a download is."""

    def read(self, amount=-1):
        if self._error:
            raise self._error
        block, self._body = (self._body, b"") if amount < 0 else (self._body[:amount], self._body[amount:])
        return block


@unittest.skipIf(os.name == "nt", "a shell script stands for traffic_tool")
class RematchCommandTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = tmp.name
        self.tool = os.path.join(self.dir, "traffic_tool")
        with open(self.tool, "w") as f:
            f.write(FAKE_TOOL)
        os.chmod(self.tool, 0o755)
        self.config = os.path.join(self.dir, "metro_config.xml")
        with open(self.config, "wb") as f:
            f.write(CONFIG_XML)
        self.countries = os.path.join(self.dir, "countries.json")
        with open(self.countries, "w") as f:
            f.write('{"v": 261201}')
        self.store = storage.MemoryStore()
        self.mwm = b"mwm"

    def args(self, **changes):
        values = dict(
            private_bucket="private",
            token_command="echo token",
            map_version=None,
            countries=self.countries,
            regions=None,
            work=os.path.join(self.dir, "work"),
            traffic_tool=self.tool,
            resources=self.dir,
            maps_url="https://maps.invalid/maps/",
            config=self.config,
            min_share=0.8,
        )
        values.update(changes)
        return argparse.Namespace(**values)

    def run_command(self, **changes):
        def opened(request, timeout=None):
            self.urls.append(request.full_url)
            return StreamResponse(self.mwm)

        self.urls = []
        with (
            mock.patch.object(main.storage, "GcsStore", side_effect=lambda client, bucket: self.store),
            mock.patch.object(main.urllib.request, "urlopen", side_effect=opened),
            mock.patch("sys.stdout", new_callable=io.StringIO) as out,
            mock.patch("sys.stderr", new_callable=io.StringIO) as err,
        ):
            code = main.cmd_rematch(self.args(**changes))
        return code, out.getvalue() + err.getvalue()

    def test_new_map_version_gets_the_regions_that_are_served(self):
        self.store.objects["match/261110/R S.match.json"] = matcher.to_json(MATCHING).encode()
        code, text = self.run_command()
        self.assertEqual(code, 0, text)
        self.assertEqual(self.urls, ["https://maps.invalid/maps/261201/R%20S.mwm"])
        new = matcher.from_json(self.store.objects["match/261201/R S.match.json"].decode())
        self.assertGreaterEqual(sum(1 for st in new.values() if st.runs), 3)
        self.assertIn("R S", text)
        self.assertIn("uploaded", text)
        with open(os.path.join(self.dir, "calls")) as f:
            self.assertIn(f"--resources_path {self.dir}", f.read())

    def test_second_run_downloads_and_uploads_nothing(self):
        self.assertEqual(self.run_command(regions=["R"])[0], 0)
        code, text = self.run_command(regions=["R"])
        self.assertEqual(code, 0)
        self.assertEqual(self.urls, [])
        # The match file, the index and the manifest of the first run.
        self.assertEqual(len(self.store.writes), 3)
        self.assertIn("unchanged", text)

    def test_map_version_can_be_given(self):
        self.assertEqual(self.run_command(regions=["R"], map_version=261305, countries=None)[0], 0)
        self.assertIn("match/261305/R.match.json", self.store.objects)

    def test_failing_tool_is_reported_with_what_it_said(self):
        self.mwm = b"broken"
        code, text = self.run_command(regions=["R"])
        self.assertEqual(code, 1)
        self.assertIn("cannot read the map", text)
        self.assertEqual(self.store.writes, [roads_index.MANIFEST_NAME])  # no region, but the manifest is right
        self.assertEqual(json.loads(self.store.objects[roads_index.MANIFEST_NAME])["regions"], [])

    def test_manifest_lists_the_indexes(self):
        self.store.objects["roads/261110/Old.reportable.json"] = b"{}"
        code, text = self.run_command(regions=["R"])
        self.assertEqual(code, 0, text)
        self.assertEqual(json.loads(self.store.objects[roads_index.MANIFEST_NAME])["regions"],
                         [[261110, "Old"], [261201, "R"]])
        self.assertIn("roads/manifest.json: uploaded", text)

    def test_failed_manifest_is_a_failure(self):
        real = self.store.write

        def write(name, *args):
            if name == roads_index.MANIFEST_NAME:
                raise OSError("denied")
            real(name, *args)

        self.store.write = write
        code, text = self.run_command(regions=["R"])
        self.assertEqual(code, 1)
        self.assertIn("roads/manifest.json: failed (OSError: denied)", text)

    def test_no_regions_is_a_failure(self):
        code, text = self.run_command()
        self.assertEqual(code, 1)
        self.assertIn("--regions", text)

    def test_refusal_is_a_failure(self):
        self.store.objects["match/261110/R.match.json"] = matcher.to_json(
            {f"S{i}": matcher.Station(60.0, [(i, 0, 1, False)]) for i in range(100)}
        ).encode()
        code, text = self.run_command()
        self.assertEqual(code, 1)
        self.assertIn("refused", text)
        self.assertNotIn("match/261201/R.match.json", self.store.objects)

    def test_token_command(self):
        self.assertEqual(main.token_command("echo abc")(), "abc")
        with self.assertRaises(OSError) as raised:
            main.token_command("sh -c 'echo secret; exit 3'")()
        self.assertNotIn("secret", str(raised.exception))

    def test_download_is_whole_or_an_error(self):
        path = os.path.join(self.dir, "x.mwm")
        with urlopen(StreamResponse(b"abc")):
            main.download("https://maps.invalid/x.mwm", path)
        with open(path, "rb") as f:
            self.assertEqual(f.read(), b"abc")
        with urlopen(StreamResponse(error=http.client.IncompleteRead(b"half"))), self.assertRaises(OSError):
            main.download("https://maps.invalid/x.mwm", path)
        with urlopen(StreamResponse(b"abc")), self.assertRaises(ValueError):
            main.download("https://maps.invalid/x.mwm", path, max_size=2)


if __name__ == "__main__":
    unittest.main()
