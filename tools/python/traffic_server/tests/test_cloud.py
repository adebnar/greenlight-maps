import json
import time
import unittest
from unittest import mock

from traffic_server import cloud, crowd, incident_roads, matcher, mndot, storage
from traffic_server import runs as traffic_runs
from traffic_server import incidents_format as inf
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

    def run_once(self, now, sample=None, error=None, cold=False, level="INFO", read_incidents=None):
        """One call of the service. |cold|: by a new instance, which knows only what is in the buckets."""

        def read_feed():
            if error:
                raise error
            return sample

        if cold:
            self.memory = cloud.Memory()
        with self.assertLogs("traffic_server", level):
            return cloud.run_once(self.public, self.private, read_feed, now, memory=self.memory,
                                  read_incidents=read_incidents)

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
                "crowd_age": None,
                "crowd_runs": 0,
                "filled_stations": 0,
            },
        )
        json.dumps(summary)

    def test_a_match_file_with_a_near_that_is_not_one_is_published_as_measured(self):
        for near in ('[["S9"],null]', '[[],null]', '"S9"', '[["S9",1e400],null]', '[null,["S9",-5]]'):
            with self.subTest(near=near):
                self.public, self.private, self.memory = Store(), Store(), cloud.Memory()
                put_match(self.private, "261110/A", MATCHING_A)
                self.private.objects["match/261110/B.match.json"] = (
                    '{"stations":{"S2":{"limit_mph":60.0,"runs":[[20,0,1,false]],"near":%s}}}' % near).encode()
                with self.assertLogs("traffic_server", "WARNING") as logs:
                    summary = cloud.run_once(self.public, self.private, lambda: (T0, SPEEDS), T0 + 20,
                                             memory=self.memory)
                self.assertEqual(len(logs.output), 1)
                self.assertEqual(self.published(A), JAM_A)
                self.assertEqual(self.published(B), FREE_B)
                self.assertEqual((summary["ok"], summary["regions"], summary["failed"], summary["errors"]),
                                 (True, 2, 0, []))

    def test_a_match_file_that_cannot_be_read_does_not_stop_the_others(self):
        # A number no float holds, and a run of one number: errors of other kinds than a missing key.
        for station in ('{"limit_mph":1%s,"runs":[]}' % ("0" * 400), '{"limit_mph":60.0,"runs":[7]}'):
            with self.subTest(station=station):
                self.memory = cloud.Memory()
                self.private.objects["match/261110/B.match.json"] = ('{"stations":{"S2":%s}}' % station).encode()
                summary = self.run_once(T0 + 20, (T0, SPEEDS), level="ERROR")
                self.assertEqual(self.published(A), JAM_A)
                self.assertEqual((summary["ok"], summary["regions"]), (False, 1))
                self.assertIn("match/261110/B.match.json", summary["errors"][0])

    def test_stations_without_a_speed_are_estimated_and_counted(self):
        def between(prefix, fid):
            """Three stations 500 m apart with four segments each; the one in the middle is |prefix|2."""
            a, d, b = (prefix + n for n in "123")
            return {a: matcher.Station(60.0, [(fid, 0, 4, False)], (None, (d, 500))),
                    d: matcher.Station(60.0, [(fid, 4, 4, False)], ((a, 500), (b, 500))),
                    b: matcher.Station(60.0, [(fid, 8, 4, False)], ((d, 500), None))}

        put_match(self.private, "261110/A", {**between("S", 10), **between("T", 11)})
        put_match(self.private, "261110/B", between("U", 20))
        speeds = {s: 30.0 for s in ("S1", "S3", "T1", "T3", "U1", "U3")}
        summary = self.run_once(T0 + 20, (T0, speeds))
        self.assertEqual(self.published(A), [tf.Run(10, 0, 12, False, tf.G3), tf.Run(11, 0, 12, False, tf.G3)])
        self.assertEqual(self.published(B), [tf.Run(20, 0, 12, False, tf.G3)])
        # Stations, of all regions: not their 12 segments, and not the 6 with a speed.
        self.assertEqual((summary["stations"], summary["filled_stations"], summary["ok"]), (6, 3, True))
        # With a speed again, none is estimated.
        summary = self.run_once(T0 + 50, (T0 + 30, {**speeds, "S2": 30.0, "T2": 30.0, "U2": 30.0}))
        self.assertEqual(summary["filled_stations"], 0)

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


def crowd_state(made, regions) -> bytes:
    """What the report server writes: {"<version>/<Region>": [[fid, first, count, reverse, group], ...]}."""
    return json.dumps({"version": 1, "made": made, "regions": regions}).encode()


CROWD_A = {"261110/A": [[30, 0, 3, 0, tf.G1]]}
CROWD_RUN_A = tf.Run(30, 0, 3, False, tf.G1, True)


class CrowdTest(CloudTestCase):
    def put_crowd(self, made, regions=CROWD_A):
        self.private.objects[crowd.STATE_NAME] = crowd_state(made, regions)

    def test_constants(self):
        self.assertEqual((crowd.MAX_STATE_AGE_S, crowd.MAX_STATE_FUTURE_S), (300, 60))
        self.assertEqual(crowd.STATE_NAME, "crowd/state.json")

    def test_fresh_state_adds_its_runs_to_its_region_only(self):
        self.put_crowd(T0 + 5)
        summary = self.run_once(T0 + 20, (T0, SPEEDS))
        self.assertEqual(self.published(A), JAM_A + [CROWD_RUN_A])
        self.assertEqual(self.published(B), FREE_B)
        self.assertEqual((summary["ok"], summary["crowd_age"], summary["crowd_runs"]), (True, 15, 1))
        self.assertIn(crowd.STATE_NAME, self.private.reads)

    def test_crowd_never_overrides_the_feed(self):
        self.put_crowd(T0 + 5, {"261110/A": [[10, 0, 4, 0, tf.G0]], "261110/B": [[20, 0, 1, 0, tf.G0]]})
        summary = self.run_once(T0 + 20, (T0, SPEEDS))
        self.assertEqual(self.published(A), JAM_A + [tf.Run(10, 2, 2, False, tf.G0, True)])
        self.assertEqual(self.published(B), FREE_B)
        self.assertEqual(summary["crowd_runs"], 1)

    def test_unusable_state_changes_nothing(self):
        self.run_once(T0 + 20, (T0, SPEEDS))
        cases = {
            "301 s old": crowd_state(T0 + 80 - 301, CROWD_A),
            "61 s ahead": crowd_state(T0 + 80 + 61, CROWD_A),
            "malformed": b'{"version": 1, "made": ',
            "not a state": crowd_state(T0 + 80, {"261110/A": [[30, 0, 0, 0, tf.G1]]}),
            "unknown region": crowd_state(T0 + 80, {"261110/Z": [[30, 0, 3, 0, tf.G1]], "1/A": [[30, 0, 3, 0, tf.G1]]}),
        }
        for case, data in cases.items():
            with self.subTest(case=case):
                self.private.objects[crowd.STATE_NAME] = data
                self.public.writes.clear()
                summary = self.run_once(T0 + 80, (T0 + 60, SPEEDS), cold=True, level="INFO")
                self.assertEqual(self.public.writes, [])
                self.assertEqual(self.published(A), JAM_A)
                self.assertTrue(summary["ok"])
                self.assertEqual(summary["errors"], [])
                self.assertEqual(summary["crowd_runs"], 0)
                if case == "unknown region":
                    self.assertEqual(summary["crowd_age"], 0)
                else:
                    self.assertIsNone(summary["crowd_age"])

    def test_state_at_the_limits_is_used(self):
        for made in (T0 + 80 - 300, T0 + 80 + 60):
            with self.subTest(made=made):
                self.put_crowd(made)
                summary = self.run_once(T0 + 80, (T0 + 60, SPEEDS), cold=True)
                self.assertEqual(self.published(A), JAM_A + [CROWD_RUN_A])
                self.assertEqual(summary["crowd_age"], T0 + 80 - made)

    def test_unreadable_state_is_a_warning_and_no_crowd(self):
        self.put_crowd(T0 + 5)
        self.private.fail_reads.add(crowd.STATE_NAME)
        with self.assertLogs("traffic_server.cloud", "WARNING") as logs:
            summary = cloud.run_once(self.public, self.private, lambda: (T0, SPEEDS), T0 + 20, memory=self.memory)
        self.assertTrue(any(crowd.STATE_NAME in m for m in logs.output), logs.output)
        self.assertEqual(self.published(A), JAM_A)
        self.assertEqual(
            (summary["ok"], summary["crowd_age"], summary["crowd_runs"], summary["errors"]), (True, None, 0, [])
        )

    def test_state_that_disappears_takes_its_runs_along(self):
        self.put_crowd(T0 + 5)
        self.run_once(T0 + 20, (T0, SPEEDS))
        self.assertEqual(self.published(A), JAM_A + [CROWD_RUN_A])
        del self.private.objects[crowd.STATE_NAME]
        self.public.writes.clear()
        summary = self.run_once(T0 + 80, (T0 + 60, SPEEDS), cold=True)
        self.assertEqual(self.public.writes, [A])
        self.assertEqual(self.published(A), JAM_A)
        self.assertEqual((summary["crowd_age"], summary["crowd_runs"]), (None, 0))

    def test_unchanged_feed_and_crowd_write_nothing_within_a_step(self):
        self.put_crowd(T0 + 5)
        self.run_once(T0 + 20, (T0, SPEEDS))
        self.public.writes.clear()
        for minute in range(1, 5):
            # The report server writes its state every minute, with a new time and the same jams.
            self.put_crowd(T0 + 5 + 60 * minute)
            summary = self.run_once(T0 + 20 + 60 * minute, (T0 + 60 * minute, SPEEDS), cold=True)
            self.assertEqual((summary["changed"], summary["crowd_runs"]), (0, 1))
        self.assertEqual(self.public.writes, [])

    def test_crowd_runs_are_published_when_the_feed_is_stale(self):
        self.run_once(T0 + 20, (T0, SPEEDS))
        self.put_crowd(T0 + 400)
        summary = self.run_once(T0 + 410, error=OSError("HTTP 503"), cold=True, level="WARNING")
        self.assertTrue(summary["stale"])
        self.assertEqual(self.published(A), [CROWD_RUN_A])
        self.assertEqual(self.published(B), [])
        self.assertEqual(summary["crowd_runs"], 1)

    def test_constants_of_the_size(self):
        self.assertEqual(crowd.MAX_STATE_BYTES, 1 << 20)

    def test_hostile_states_change_nothing(self):
        self.run_once(T0 + 20, (T0, SPEEDS))
        whole = {"261110/A": [[i, 0, 32768, 0, tf.G1] for i in range(100)]}
        big = crowd_state(T0 + 75, CROWD_A)
        big = big[:-1] + b" " * (crowd.MAX_STATE_BYTES + 1 - len(big)) + b"}"
        self.assertEqual(len(big), crowd.MAX_STATE_BYTES + 1)
        cases = {
            "100 whole features": crowd_state(T0 + 75, whole),
            "made of 400 digits": b'{"version": 1, "made": ' + b"9" * 400 + b', "regions": {}}',
            "1 MiB + 1 byte": big,
        }
        for case, data in cases.items():
            with self.subTest(case=case):
                self.private.objects[crowd.STATE_NAME] = data
                self.public.writes.clear()
                started = time.monotonic()
                summary = self.run_once(T0 + 80, (T0 + 60, SPEEDS), cold=True)
                self.assertLess(time.monotonic() - started, 1.0)
                self.assertEqual(self.public.writes, [])
                self.assertEqual(self.published(A), JAM_A)
                self.assertEqual((summary["ok"], summary["crowd_age"], summary["crowd_runs"]), (True, None, 0))
        # Just within the size: used.
        ok = crowd_state(T0 + 75, CROWD_A)
        self.private.objects[crowd.STATE_NAME] = ok[:-1] + b" " * (crowd.MAX_STATE_BYTES - len(ok)) + b"}"
        self.assertEqual(self.run_once(T0 + 80, (T0 + 60, SPEEDS), cold=True)["crowd_runs"], 1)

    def test_any_failure_of_the_crowd_state_is_no_crowd(self):
        self.put_crowd(T0 + 5)
        with mock.patch.object(cloud.crowd, "parse_state", side_effect=RuntimeError("bug")):
            summary = self.run_once(T0 + 20, (T0, SPEEDS), level="WARNING")
        self.assertEqual(self.published(A), JAM_A)
        self.assertEqual((summary["ok"], summary["crowd_age"], summary["failed"]), (True, None, 0))

    def test_a_merge_that_fails_for_one_region_publishes_its_feed(self):
        self.put_crowd(T0 + 5, {"261110/A": [[30, 0, 3, 0, tf.G1]], "261110/B": [[31, 0, 2, 0, tf.G1]]})
        real = traffic_runs.merge_crowd

        def merge(feed, runs):
            if any(r.fid == 30 for r in runs):
                raise RuntimeError("bug")
            return real(feed, runs)

        with mock.patch.object(traffic_runs, "merge_crowd", side_effect=merge):
            summary = self.run_once(T0 + 20, (T0, SPEEDS), level="WARNING")
        self.assertEqual(self.published(A), JAM_A)
        self.assertEqual(self.published(B), FREE_B + [tf.Run(31, 0, 2, False, tf.G1, True)])
        self.assertEqual((summary["ok"], summary["failed"], summary["changed"], summary["crowd_runs"]), (True, 0, 2, 1))
        self.assertIn("RuntimeError", " ".join(summary["errors"]))

    def test_crowd_that_would_exceed_the_limit_of_the_app_is_left_out(self):
        self.put_crowd(T0 + 5)
        with mock.patch.object(tf, "MAX_SEGMENTS", 4):
            summary = self.run_once(T0 + 20, (T0, SPEEDS), level="WARNING")
        self.assertEqual(self.published(A), JAM_A)
        self.assertTrue(summary["ok"])
        self.assertEqual(summary["crowd_runs"], 0)
        self.assertEqual(len(summary["errors"]), 1)
        self.assertIn(A, summary["errors"][0])
        self.assertIn("crowd", summary["errors"][0])


class RegionsTest(CloudTestCase):
    def test_regions_are_read_once_in_ten_minutes(self):
        self.run_once(T0, (T0, SPEEDS))
        self.assertEqual(self.private.lists, 1)
        put_match(self.private, "261110/Cote d'Ivoire", MATCHING_A)
        self.private.reads.clear()
        summary = self.run_once(T0 + 599, (T0 + 590, SPEEDS))
        self.assertEqual(self.private.lists, 1)
        # The state of the samples and the crowd state, every cycle; no match file.
        self.assertEqual(self.private.reads, [cloud.STATE_NAME, crowd.STATE_NAME])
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



INC_A, INC_B = "261110/A.incidents", "261110/B.incidents"
GEOMETRY_A = incident_roads.name(261110, "A")


def put_geometry(store):
    # Feature 10 eastbound along 45 N, two segments; MATCHING_A has its segments 0 and 1.
    store.objects[GEOMETRY_A] = incident_roads.build([matcher.Road(10, True, "motorway", False, "I 94",
                                                                   [(45.0, -93.31), (45.0, -93.30), (45.0, -93.29)])])
    # B has no motorway or trunk road near A.
    store.objects[incident_roads.name(261110, "B")] = incident_roads.build([matcher.Road(
        20, True, "motorway", False, "I 35", [(47.0, -93.31), (47.0, -93.30)])])


def closing_incident(name="i1", lanes=(2, 2)):
    return mndot.Incident(name, 0, T0 - 600, "", "Mainline", "I-94", "EB", "", 45.00002, -93.295, lanes, True)


class IncidentsTest(CloudTestCase):
    def setUp(self):
        super().setUp()
        put_geometry(self.private)

    def test_incidents_files_and_closures(self):
        summary = self.run_once(T0 + 20, (T0, SPEEDS), read_incidents=lambda: (T0, [closing_incident()]))
        self.assertEqual(self.published(A), [tf.Run(10, 0, 1, False, tf.G2), tf.Run(10, 1, 1, False, tf.TEMP_BLOCK)])
        made, [entry] = inf.decode(self.public.objects[INC_A])
        self.assertEqual((made, entry.segment, entry.closes), (traffic_runs.file_timestamp(T0 + 20), (10, 1, 0), True))
        self.assertEqual(inf.decode(self.public.objects[INC_B]), (traffic_runs.file_timestamp(T0 + 20), []))
        self.assertEqual(self.public.metadata[INC_A], self.public.metadata[A])
        self.assertEqual((summary["ok"], summary["incidents"], summary["incidents_error"]), (True, 1, None))
        self.assertEqual((summary["incidents_placed"], summary["incidents_closing"]), (1, 1))
        # The same incidents again: nothing is written.
        self.public.writes.clear()
        self.run_once(T0 + 80, (T0 + 60, SPEEDS), read_incidents=lambda: (T0 + 60, [closing_incident()]))
        self.assertEqual(self.public.writes, [])
        # Gone from the feed: gone from both files.
        self.run_once(T0 + 140, (T0 + 120, SPEEDS), read_incidents=lambda: (T0 + 120, []))
        self.assertEqual(self.published(A), JAM_A)
        self.assertEqual(inf.decode(self.public.objects[INC_A])[1], [])

    def test_incidents_feed_down_leaves_the_traffic_as_without(self):
        self.run_once(T0 + 20, (T0, SPEEDS))
        traffic = dict(self.public.objects)

        def down():
            raise OSError("HTTP 503")

        for read_incidents, error in ((down, "OSError"), (lambda: (T0 - 901, [closing_incident()]), "StaleFeed"),
                                      (lambda: (T0, [closing_incident(lanes=(9,))]), "ValueError")):
            with self.subTest(error):
                self.public = Store()
                self.private.objects.pop(cloud.STATE_NAME, None)
                summary = self.run_once(T0 + 20, (T0, SPEEDS), read_incidents=read_incidents, cold=True)
                self.assertEqual({n: self.public.objects[n] for n in (A, B)}, traffic)
                empty = inf.encode([], traffic_runs.file_timestamp(T0 + 20))
                self.assertEqual((self.public.objects[INC_A], self.public.objects[INC_B]), (empty, empty))
                self.assertEqual((summary["ok"], summary["failed"], summary["incidents"], summary["incidents_error"]),
                                 (True, 0, None, error))

    def test_a_missed_read_is_held_over_for_5_minutes(self):
        summary = self.run_once(T0 + 20, (T0, SPEEDS), read_incidents=lambda: (T0, [closing_incident()]))
        self.assertIsNone(summary["incidents_held_s"])
        traffic, before = self.published(A), inf.decode(self.public.objects[INC_A])[1]

        def down():
            raise OSError("HTTP 503")

        summary = self.run_once(T0 + 80, (T0 + 60, SPEEDS), read_incidents=down, level="WARNING")
        self.assertEqual((summary["incidents"], summary["incidents_error"], summary["incidents_held_s"]),
                         (1, "OSError", 80))
        self.assertEqual((summary["incidents_placed"], summary["incidents_closing"]), (1, 1))
        self.assertEqual(inf.decode(self.public.objects[INC_A]), (traffic_runs.file_timestamp(T0 + 80), before))
        self.assertEqual(self.published(A), traffic)
        # Down for 6 minutes: nothing.
        summary = self.run_once(T0 + 360, (T0 + 340, SPEEDS), read_incidents=down, level="WARNING")
        self.assertEqual((summary["incidents"], summary["incidents_error"], summary["incidents_held_s"]),
                         (None, "OSError", None))
        self.assertEqual(inf.decode(self.public.objects[INC_A])[1], [])
        self.assertEqual(self.published(A), JAM_A)
        # A new instance has nothing to hold.
        self.run_once(T0 + 380, (T0 + 360, SPEEDS), read_incidents=lambda: (T0 + 360, [closing_incident()]))
        summary = self.run_once(T0 + 440, (T0 + 420, SPEEDS), read_incidents=down, cold=True, level="WARNING")
        self.assertEqual((summary["incidents"], summary["incidents_held_s"]), (None, None))
        self.assertEqual(inf.decode(self.public.objects[INC_A])[1], [])

    def test_without_incident_roads_no_incident_is_published_and_it_is_told(self):
        del self.private.objects[GEOMETRY_A]
        read = lambda: (T0, [closing_incident()])  # noqa: E731
        summary = self.run_once(T0 + 20, (T0, SPEEDS), read_incidents=read)
        self.assertEqual(self.published(A), JAM_A)
        self.assertEqual(inf.decode(self.public.objects[INC_A])[1], [])
        self.assertEqual((summary["ok"], summary["incidents"], summary["incidents_error"]),
                         (True, 0, "MissingIncidentRoads"))
        # Asked again after the interval of the match files, not every cycle.
        self.run_once(T0 + 80, (T0 + 60, SPEEDS), read_incidents=read)
        self.assertEqual(self.private.reads.count(GEOMETRY_A), 1)

    def test_a_corrupt_incident_roads_object_is_told_and_not_read_every_cycle(self):
        self.private.objects[GEOMETRY_A] = b"\x1f\x8b broken"
        read = lambda: (T0, [closing_incident()])  # noqa: E731
        summary = self.run_once(T0 + 20, (T0, SPEEDS), read_incidents=read, level="WARNING")
        self.assertEqual((summary["ok"], summary["incidents"], summary["incidents_error"]), (True, 0, "ValueError"))
        summary = self.run_once(T0 + 80, (T0 + 60, SPEEDS), read_incidents=read)
        self.assertEqual(summary["incidents_error"], "ValueError")
        self.assertEqual(self.private.reads.count(GEOMETRY_A), 1)
        put_geometry(self.private)
        summary = self.run_once(T0 + 20 + cloud.REGIONS_TTL_S, (T0 + 120, SPEEDS), read_incidents=read)
        self.assertEqual((summary["incidents"], summary["incidents_error"]), (1, None))

    def test_closures_that_fail_leave_the_traffic_as_without(self):
        self.run_once(T0 + 20, (T0, SPEEDS))
        traffic = {n: self.public.objects[n] for n in (A, B)}
        self.public = Store()
        self.private.objects.pop(cloud.STATE_NAME)
        with mock.patch.object(traffic_runs, "with_closures", side_effect=RuntimeError("bug")):
            summary = self.run_once(T0 + 20, (T0, SPEEDS), read_incidents=lambda: (T0, [closing_incident()]),
                                    cold=True)
        self.assertEqual({n: self.public.objects[n] for n in (A, B)}, traffic)
        self.assertEqual((summary["ok"], summary["failed"], summary["incidents_error"]), (True, 0, "RuntimeError"))

    def test_incident_roads_are_read_once_per_interval(self):
        read = lambda: (T0, [closing_incident()])  # noqa: E731
        self.run_once(T0 + 20, (T0, SPEEDS), read_incidents=read)
        self.run_once(T0 + 80, (T0 + 60, SPEEDS), read_incidents=read)
        self.assertEqual(self.private.reads.count(GEOMETRY_A), 1)
        self.run_once(T0 + 20 + cloud.REGIONS_TTL_S, (T0 + 120, SPEEDS), read_incidents=read)
        self.assertEqual(self.private.reads.count(GEOMETRY_A), 2)

    def test_an_incidents_file_that_cannot_be_written_is_not_a_failure(self):
        self.public.fail_writes.add(INC_A)
        summary = self.run_once(T0 + 20, (T0, SPEEDS), read_incidents=lambda: (T0, [closing_incident()]),
                                level="WARNING")
        self.assertEqual((summary["ok"], summary["failed"], summary["incidents_error"]), (True, 0, "OSError"))
        self.assertIn(INC_B, self.public.objects)
        # Not remembered as written: written at the next call.
        self.public.fail_writes.clear()
        self.run_once(T0 + 80, (T0 + 60, SPEEDS), read_incidents=lambda: (T0, [closing_incident()]))
        self.assertIn(INC_A, self.public.objects)

    def test_without_an_incidents_feed_there_are_no_incidents_files(self):
        summary = self.run_once(T0 + 20, (T0, SPEEDS))
        self.assertEqual(sorted(self.public.objects), [A, B])
        self.assertNotIn("incidents", summary)


if __name__ == "__main__":
    unittest.main()
