import json
import unittest

from traffic_server import cloud, matcher, storage
from traffic_server import traffic_format as tf

# Ten seconds into a step of the timestamp of the files: the minutes that follow are in the same step.
T0 = 1795806010
A, B, C = "261110/A.traffic", "261110/B.traffic", "261110/Cote d'Ivoire.traffic"
MATCHING_A = {"S1": matcher.Station(60.0, [(10, 0, 2, False)])}
MATCHING_B = {"S2": matcher.Station(60.0, [(20, 0, 1, False)])}
JAM_A = [tf.Run(10, 0, 2, False, tf.G2)]
FREE_B = [tf.Run(20, 0, 1, False, tf.G5)]
SPEEDS = {"S1": 15.0, "S2": 59.0}


class Store(storage.MemoryStore):
    """Counts what it is asked, and fails on demand."""

    def __init__(self):
        super().__init__()
        self.lists = 0
        self.reads = []
        self.fail_writes = set()
        self.fail_reads = set()
        self.fail_list = False

    def read(self, name):
        self.reads.append(name)
        if name in self.fail_reads:
            raise OSError(f"Reading {name}: HTTP 503")
        return super().read(name)

    def write(self, name, data, content_type, cache_control):
        if name in self.fail_writes:
            raise OSError(f"Writing {name}: HTTP 503")
        super().write(name, data, content_type, cache_control)

    def list(self, prefix):
        self.lists += 1
        if self.fail_list:
            raise OSError("Listing: HTTP 503")
        return super().list(prefix)


def put_match(store, version_region: str, matching) -> None:
    store.objects[f"match/{version_region}.match.json"] = matcher.to_json(matching).encode()


class CloudTestCase(unittest.TestCase):
    def setUp(self):
        self.public = Store()
        self.private = Store()
        put_match(self.private, "261110/A", MATCHING_A)
        put_match(self.private, "261110/B", MATCHING_B)
        self.memory = cloud.Memory()

    def run_once(self, now, sample=None, error=None, cold=False, level="INFO"):
        """One call of the service. |cold|: by a new instance, which knows only what is in the buckets."""

        def read_feed():
            if error:
                raise error
            return sample

        if cold:
            self.memory = cloud.Memory()
        with self.assertLogs("traffic_server", level):
            return cloud.run_once(self.public, self.private, read_feed, now, memory=self.memory)

    def published(self, name):
        return tf.decode(self.public.objects[name])

    def state(self):
        return json.loads(self.private.objects[cloud.STATE_NAME])


class RunOnceTest(CloudTestCase):
    def test_first_run_writes_all_files(self):
        summary = self.run_once(T0 + 20, (T0, SPEEDS))
        self.assertEqual(self.published(A), JAM_A)
        self.assertEqual(self.published(B), FREE_B)
        self.assertEqual(sorted(self.public.objects), [A, B])
        # Not the default of public objects, an hour in every cache on the way.
        self.assertEqual(self.public.metadata[A], ("application/octet-stream", "no-cache, max-age=0"))
        self.assertEqual(
            summary,
            {
                "ok": True,
                "sample_time": T0,
                "accepted": True,
                "stations": 2,
                "stale": False,
                "regions": 2,
                "changed": 2,
                "failed": 0,
                "state_saved": True,
                "errors": [],
            },
        )
        json.dumps(summary)

    def test_unchanged_traffic_writes_nothing(self):
        self.run_once(T0 + 20, (T0, SPEEDS))
        self.public.writes.clear()
        summary = self.run_once(T0 + 80, (T0 + 60, SPEEDS), cold=True)
        # The objects keep their ETag, and the phones get "not modified".
        self.assertEqual(self.public.writes, [])
        self.assertEqual((summary["changed"], summary["accepted"], summary["sample_time"]), (0, True, T0 + 60))
        self.assertTrue(summary["ok"])

    def test_unchanged_traffic_is_written_again_when_its_timestamp_gets_old(self):
        # The app takes traffic older than a quarter of an hour for none: a file that says nothing
        # new must still say that the service is alive.
        now = 1795806000 + 10
        self.run_once(now, (now - 20, SPEEDS))
        self.assertEqual(tf.timestamp(self.public.objects[A]), 1795806000)
        self.public.writes.clear()
        for minute in range(1, 5):
            self.run_once(now + 60 * minute, (now + 60 * minute - 20, SPEEDS), cold=True)
        self.assertEqual(self.public.writes, [])
        summary = self.run_once(now + 300, (now + 280, SPEEDS), cold=True)
        self.assertEqual(sorted(self.public.writes), [A, B])
        self.assertEqual(summary["changed"], 2)
        self.assertEqual(tf.timestamp(self.public.objects[A]), 1795806300)
        self.assertEqual(tf.decode(self.public.objects[A]), JAM_A)

    def test_only_the_changed_region_is_rewritten(self):
        self.run_once(T0 + 20, (T0, SPEEDS))
        self.public.writes.clear()
        summary = self.run_once(T0 + 80, (T0 + 60, {"S1": 15.0, "S2": 5.0}), cold=True)
        self.assertEqual(self.public.writes, [B])
        self.assertEqual(summary["changed"], 1)
        # The median of 59 and 5.
        self.assertEqual(self.published(B), [tf.Run(20, 0, 1, False, tf.G3)])

    def test_missing_state_writes_everything(self):
        self.run_once(T0 + 20, (T0, SPEEDS))
        self.public.writes.clear()
        del self.private.objects[cloud.STATE_NAME]
        summary = self.run_once(T0 + 80, (T0 + 60, SPEEDS), cold=True)
        self.assertEqual(sorted(self.public.writes), [A, B])
        self.assertEqual(summary["changed"], 2)

    def test_feed_failure_keeps_the_last_sample_until_it_is_stale(self):
        self.run_once(T0 + 20, (T0, SPEEDS))
        for error in (OSError("HTTP 503"), ValueError("Not XML")):
            summary = self.run_once(T0 + 20 + 300, error=error, cold=True, level="WARNING")
            self.assertEqual(self.published(A), JAM_A)
            # (The files may be written again, with a new timestamp: the service is alive.)
            self.assertEqual((summary["stale"], summary["accepted"]), (False, False))
            # The feed is not ours: its failure is not a failure of the service.
            self.assertTrue(summary["ok"])
            self.assertEqual(len(summary["errors"]), 1)

        # By the clock of the server: the time stamp of the feed was 20 s older.
        summary = self.run_once(T0 + 20 + 301, error=OSError("HTTP 503"), cold=True, level="WARNING")
        self.assertEqual(self.published(A), [])
        self.assertEqual(self.published(B), [])
        self.assertEqual((summary["stale"], summary["stations"], summary["changed"]), (True, 0, 2))
        self.assertTrue(summary["ok"])

        # The feed is back.
        summary = self.run_once(T0 + 600, (T0 + 590, SPEEDS), cold=True)
        self.assertEqual(self.published(A), JAM_A)
        self.assertFalse(summary["stale"])

    def test_unexpected_feed_error_does_not_stop_the_cycle(self):
        self.run_once(T0 + 20, (T0, SPEEDS))
        summary = self.run_once(T0 + 20 + 301, error=RuntimeError("bug"), level="ERROR")
        self.assertEqual(self.published(A), [])
        self.assertTrue(summary["stale"])

    def test_feed_without_news_keeps_the_last_sample_until_it_is_stale(self):
        self.run_once(T0 + 20, (T0, SPEEDS))
        # The same sample again, or "not modified".
        for sample in ((T0, SPEEDS), None):
            summary = self.run_once(T0 + 80, sample, cold=True)
            self.assertEqual((summary["stale"], summary["accepted"]), (False, False))
            self.assertEqual(self.state()["accepted_at"], T0 + 20)
        summary = self.run_once(T0 + 400, (T0, SPEEDS), cold=True, level="WARNING")
        self.assertTrue(summary["stale"])
        self.assertEqual(self.published(A), [])

    def test_no_sample_yet_is_no_traffic(self):
        summary = self.run_once(T0, error=OSError("HTTP 503"), level="WARNING")
        self.assertEqual(self.published(A), [])
        self.assertEqual((summary["stale"], summary["sample_time"], summary["changed"]), (True, None, 2))

    def test_sample_from_the_future_is_rejected(self):
        summary = self.run_once(T0, (T0 + 121, SPEEDS), level="WARNING")
        self.assertEqual((summary["accepted"], summary["stale"], summary["sample_time"]), (False, True, None))
        self.assertEqual(self.published(A), [])
        self.assertEqual(self.state()["samples"], {})
        # Had it been accepted, every sample after it would look old.
        summary = self.run_once(T0 + 60, (T0 + 60, SPEEDS), cold=True)
        self.assertTrue(summary["accepted"])
        self.assertEqual(self.published(A), JAM_A)

    def test_sample_a_little_ahead_is_accepted(self):
        summary = self.run_once(T0, (T0 + 120, SPEEDS))
        self.assertTrue(summary["accepted"])
        self.assertEqual(self.published(A), JAM_A)

    def test_older_sample_is_rejected(self):
        self.run_once(T0 + 20, (T0, SPEEDS))
        summary = self.run_once(T0 + 80, (T0 - 30, {"S1": 59.0}), cold=True, level="WARNING")
        self.assertEqual((summary["accepted"], summary["sample_time"]), (False, T0))
        self.assertEqual(list(self.state()["samples"]), [str(T0)])
        self.assertEqual(self.state()["accepted_at"], T0 + 20)
        self.assertEqual(self.published(A), JAM_A)

    def test_state_keeps_only_the_samples_of_the_window(self):
        for i in range(5):
            self.run_once(T0 + 20 + 30 * i, (T0 + 30 * i, SPEEDS), cold=True)
        state = self.state()
        self.assertEqual(list(state["samples"]), [str(T0 + 30 * i) for i in (1, 2, 3, 4)])
        self.assertEqual(state["samples"][str(T0 + 120)], SPEEDS)
        self.assertEqual(state["accepted_at"], T0 + 140)
        self.assertEqual(sorted(state["hashes"]), [A, B])
        self.assertEqual(self.private.metadata[cloud.STATE_NAME][0], "application/json")

    def test_smoothing_goes_on_in_a_new_instance(self):
        self.run_once(T0 + 20, (T0, {"S1": 59.0}))
        self.run_once(T0 + 50, (T0 + 30, {"S1": 59.0}), cold=True)
        # One slow reading among three does not make a jam.
        self.run_once(T0 + 80, (T0 + 60, {"S1": 5.0}), cold=True)
        self.assertEqual(self.published(A), [tf.Run(10, 0, 2, False, tf.G5)])

    def test_unusable_state_is_a_fresh_start(self):
        self.run_once(T0 + 20, (T0, SPEEDS))
        good = self.state()
        bad_states = [
            b"",
            b"\xff\xfe not text",
            b"{not json",
            b"[]",
            b"null",
            b'{"version": 1}',
            json.dumps({**good, "version": 99}).encode(),
            json.dumps({**good, "samples": []}).encode(),
            json.dumps({**good, "samples": {"yesterday": {}}}).encode(),
            json.dumps({**good, "samples": {str(T0): {"S1": "fast"}}}).encode(),
            json.dumps({**good, "samples": {str(T0): [1, 2]}}).encode(),
            json.dumps({**good, "samples": {str(T0): {"S1": float("nan")}}}).encode(),
            json.dumps({**good, "accepted_at": "noon"}).encode(),
            json.dumps({**good, "hashes": [A]}).encode(),
            json.dumps({**good, "hashes": {A: 5}}).encode(),
        ]
        for bad in bad_states:
            with self.subTest(bad=bad[:40]):
                self.private.objects[cloud.STATE_NAME] = bad
                self.public.writes.clear()
                summary = self.run_once(T0 + 80, (T0 + 60, SPEEDS), cold=True, level="WARNING")
                self.assertEqual(sorted(self.public.writes), [A, B])
                self.assertTrue(summary["ok"])
                self.assertEqual(self.published(A), JAM_A)
                self.assertEqual(list(self.state()["samples"]), [str(T0 + 60)])

    def test_unreadable_state_is_a_fresh_start(self):
        self.run_once(T0 + 20, (T0, SPEEDS))
        self.public.writes.clear()
        self.private.fail_reads.add(cloud.STATE_NAME)
        summary = self.run_once(T0 + 80, (T0 + 60, SPEEDS), cold=True, level="WARNING")
        self.assertEqual(sorted(self.public.writes), [A, B])
        self.assertTrue(summary["ok"])

    def test_state_from_the_future_does_not_block_the_feed(self):
        # However it got there: every sample of the feed would be older than this one for a year.
        self.run_once(T0 + 20, (T0, SPEEDS))
        state = self.state()
        state["samples"] = {str(T0 + 365 * 86400): {"S1": 59.0}}
        state["accepted_at"] = T0 + 365 * 86400
        self.private.objects[cloud.STATE_NAME] = json.dumps(state).encode()
        summary = self.run_once(T0 + 80, (T0 + 60, SPEEDS), cold=True, level="WARNING")
        self.assertEqual((summary["accepted"], summary["sample_time"]), (True, T0 + 60))
        summary = self.run_once(T0 + 80 + 301, None, cold=True, level="WARNING")
        self.assertTrue(summary["stale"])

    def test_accepted_time_from_the_future_does_not_keep_old_traffic(self):
        self.run_once(T0 + 20, (T0, SPEEDS))
        state = self.state()
        state["accepted_at"] = T0 + 365 * 86400
        self.private.objects[cloud.STATE_NAME] = json.dumps(state).encode()
        self.assertFalse(self.run_once(T0 + 80, None, cold=True)["stale"])
        summary = self.run_once(T0 + 80 + 301, None, cold=True, level="WARNING")
        self.assertTrue(summary["stale"])
        self.assertEqual(self.published(A), [])

    def test_one_region_failing_does_not_stop_the_others(self):
        self.public.fail_writes.add(A)
        summary = self.run_once(T0 + 20, (T0, SPEEDS), level="ERROR")
        self.assertEqual(sorted(self.public.objects), [B])
        self.assertEqual((summary["ok"], summary["changed"], summary["failed"]), (False, 1, 1))
        self.assertIn(A, summary["errors"][0])
        self.assertTrue(summary["state_saved"])

        # It is written as soon as it can be, although the traffic is the same.
        self.public.fail_writes.clear()
        summary = self.run_once(T0 + 80, (T0 + 60, SPEEDS), cold=True)
        self.assertEqual(self.published(A), JAM_A)
        self.assertEqual((summary["ok"], summary["changed"], summary["failed"]), (True, 1, 0))

    def test_failed_rewrite_is_tried_again(self):
        # The upload may have arrived although it timed out: what the bucket has is not known.
        self.run_once(T0 + 20, (T0, SPEEDS))
        self.public.fail_writes.add(A)
        self.run_once(T0 + 80, (T0 + 60, {"S1": 59.0, "S2": 59.0}), cold=True, level="ERROR")
        self.public.fail_writes.clear()
        self.public.writes.clear()
        self.run_once(T0 + 200, (T0 + 190, SPEEDS), cold=True)
        self.assertEqual(self.public.writes, [A])

    def test_region_that_cannot_be_encoded_does_not_stop_the_others(self):
        put_match(self.private, "261110/A", {"S1": matcher.Station(60.0, [(1 << 40, 0, 2, False)])})
        summary = self.run_once(T0 + 20, (T0, SPEEDS), level="ERROR")
        self.assertEqual(sorted(self.public.objects), [B])
        self.assertEqual((summary["ok"], summary["failed"]), (False, 1))

    def test_state_that_cannot_be_saved_is_reported(self):
        self.private.fail_writes.add(cloud.STATE_NAME)
        summary = self.run_once(T0 + 20, (T0, SPEEDS), level="ERROR")
        self.assertEqual((summary["ok"], summary["state_saved"], summary["changed"], summary["failed"]), (False, False, 2, 0))
        self.assertIn(cloud.STATE_NAME, summary["errors"][0])
        self.assertEqual(self.published(A), JAM_A)

    def test_after_a_lost_state_the_hashes_are_not_trusted(self):
        self.run_once(T0 + 20, (T0, SPEEDS))
        # B changes in the bucket, but the state keeps the hash of the B before.
        self.private.fail_writes.add(cloud.STATE_NAME)
        self.run_once(T0 + 200, (T0 + 190, {"S1": 15.0, "S2": 4.0}), level="ERROR")
        self.assertEqual(self.published(B), [tf.Run(20, 0, 1, False, tf.G0)])
        self.private.fail_writes.clear()
        # B is as it was before. Going by the state, there would be nothing to write.
        summary = self.run_once(T0 + 400, (T0 + 390, SPEEDS))
        self.assertEqual(self.published(B), FREE_B)
        self.assertTrue(summary["ok"])
        self.public.writes.clear()
        self.run_once(T0 + 460, (T0 + 450, SPEEDS))
        self.assertEqual(self.public.writes, [])


class RegionsTest(CloudTestCase):
    def test_regions_are_read_once_in_ten_minutes(self):
        self.run_once(T0, (T0, SPEEDS))
        self.assertEqual(self.private.lists, 1)
        put_match(self.private, "261110/Cote d'Ivoire", MATCHING_A)
        self.private.reads.clear()
        summary = self.run_once(T0 + 599, (T0 + 590, SPEEDS))
        self.assertEqual(self.private.lists, 1)
        self.assertEqual(self.private.reads, [cloud.STATE_NAME])
        self.assertEqual(summary["regions"], 2)

        # A new match file needs no new deployment.
        summary = self.run_once(T0 + 600, (T0 + 595, SPEEDS))
        self.assertEqual(self.private.lists, 2)
        self.assertEqual((summary["regions"], summary["changed"]), (3, 1))
        self.assertEqual(self.published(C), JAM_A)

    def test_new_instance_reads_the_regions(self):
        self.run_once(T0, (T0, SPEEDS))
        put_match(self.private, "261110/Cote d'Ivoire", MATCHING_A)
        self.assertEqual(self.run_once(T0 + 60, (T0 + 60, SPEEDS), cold=True)["regions"], 3)

    def test_only_match_files_are_regions(self):
        for name in ("match/latest/X.match.json", "match/261110/sub/X.match.json", "match/261110/notes.txt"):
            self.private.objects[name] = matcher.to_json(MATCHING_A).encode()
        self.private.objects["match/261110/.match.json"] = matcher.to_json(MATCHING_A).encode()
        self.private.objects["other/261110/X.match.json"] = matcher.to_json(MATCHING_A).encode()
        put_match(self.private, "261201/A", MATCHING_A)
        summary = self.run_once(T0, (T0, SPEEDS))
        self.assertEqual(sorted(self.public.objects), [A, B, "261201/A.traffic"])
        self.assertTrue(summary["ok"])

    def test_removed_region_is_forgotten(self):
        self.run_once(T0, (T0, SPEEDS))
        del self.private.objects["match/261110/B.match.json"]
        summary = self.run_once(T0 + 600, (T0 + 595, SPEEDS))
        self.assertEqual(summary["regions"], 1)
        self.assertEqual(list(self.state()["hashes"]), [A])

    def test_without_regions_the_cycle_fails(self):
        self.private.fail_list = True
        with self.assertRaises(OSError):
            cloud.run_once(self.public, self.private, lambda: (T0, SPEEDS), T0, memory=self.memory)
        # And asks again the next time.
        self.private.fail_list = False
        self.assertTrue(self.run_once(T0 + 60, (T0 + 60, SPEEDS))["ok"])

    def test_no_match_files_is_a_failure(self):
        self.private.objects.clear()
        summary = self.run_once(T0, (T0, SPEEDS), level="ERROR")
        self.assertEqual((summary["ok"], summary["regions"]), (False, 0))
        put_match(self.private, "261110/A", MATCHING_A)
        self.assertTrue(self.run_once(T0 + 60, (T0 + 60, SPEEDS))["ok"])

    def test_failed_refresh_keeps_the_regions(self):
        self.run_once(T0, (T0, SPEEDS))
        self.private.fail_list = True
        summary = self.run_once(T0 + 600, (T0 + 595, SPEEDS), level="WARNING")
        self.assertEqual((summary["ok"], summary["regions"]), (True, 2))
        # It asks again the next time, not in ten minutes.
        self.private.fail_list = False
        put_match(self.private, "261110/Cote d'Ivoire", MATCHING_A)
        self.assertEqual(self.run_once(T0 + 660, (T0 + 655, SPEEDS))["regions"], 3)

    def test_broken_match_file_does_not_stop_the_others(self):
        for bad in (b"{not json", b"{}", b'{"stations": {"S1": {"limit_mph": "x", "runs": []}}}', b"\xff"):
            with self.subTest(bad=bad):
                self.private.objects["match/261110/A.match.json"] = bad
                summary = self.run_once(T0, (T0, SPEEDS), cold=True, level="ERROR")
                self.assertEqual((summary["ok"], summary["regions"]), (False, 1))
                self.assertIn("match/261110/A.match.json", summary["errors"][0])
                self.assertEqual(self.published(B), FREE_B)
        # Reported for as long as it is broken, and read again as soon as it is not.
        self.assertFalse(self.run_once(T0 + 60, (T0 + 60, SPEEDS), level="ERROR")["ok"])
        put_match(self.private, "261110/A", MATCHING_A)
        summary = self.run_once(T0 + 120, (T0 + 120, SPEEDS))
        self.assertEqual((summary["ok"], summary["regions"]), (True, 2))

    def test_match_file_that_breaks_keeps_its_last_good_version(self):
        self.run_once(T0, (T0, SPEEDS))
        self.private.fail_reads.add("match/261110/A.match.json")
        summary = self.run_once(T0 + 600, (T0 + 595, SPEEDS), level="ERROR")
        self.assertEqual((summary["ok"], summary["regions"]), (False, 2))
        self.assertEqual(self.published(A), JAM_A)


class StoreTest(unittest.TestCase):
    def test_memory_store(self):
        store = storage.MemoryStore()
        self.assertIsNone(store.read("a/b"))
        store.write("a/b", b"1", "text/plain", "no-store")
        store.write("a/c", b"2", "text/plain", "no-store")
        store.write("b", b"3", "text/plain", "no-store")
        self.assertEqual(store.read("a/b"), b"1")
        self.assertEqual(store.list("a/"), ["a/b", "a/c"])
        self.assertEqual(store.writes, ["a/b", "a/c", "b"])
        self.assertEqual(store.metadata["b"], ("text/plain", "no-store"))

    def test_gcs_store_is_bound_to_its_bucket(self):
        calls = []

        class Client:
            def read(self, bucket, name):
                calls.append(("read", bucket, name))
                return b"data"

            def write(self, bucket, name, data, content_type, cache_control):
                calls.append(("write", bucket, name, data, content_type, cache_control))

            def list(self, bucket, prefix):
                calls.append(("list", bucket, prefix))
                return ["match/x"]

        store = storage.GcsStore(Client(), "bucket")
        self.assertEqual(store.read("n"), b"data")
        store.write("n", b"d", "text/plain", "no-store")
        self.assertEqual(store.list("match/"), ["match/x"])
        self.assertEqual(
            calls,
            [("read", "bucket", "n"), ("write", "bucket", "n", b"d", "text/plain", "no-store"), ("list", "bucket", "match/")],
        )


if __name__ == "__main__":
    unittest.main()
