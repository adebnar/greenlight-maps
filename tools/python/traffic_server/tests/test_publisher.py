import http.client
import os
import tempfile
import time
import unittest
import zlib
from unittest import mock

from traffic_server import matcher, publisher
from traffic_server import traffic_format as tf


class SpeedGroupTest(unittest.TestCase):
    def test_thresholds_are_those_of_the_app(self):
        # libs/traffic/speed_groups.cpp: 8, 16, 33, 58 and 83 percent of the free-flow speed.
        self.assertEqual(publisher.speed_group(4.8, 60), tf.G0)
        self.assertEqual(publisher.speed_group(5, 60), tf.G1)
        self.assertEqual(publisher.speed_group(9.6, 60), tf.G1)
        self.assertEqual(publisher.speed_group(19, 60), tf.G2)
        self.assertEqual(publisher.speed_group(30, 60), tf.G3)
        self.assertEqual(publisher.speed_group(45, 60), tf.G4)
        self.assertEqual(publisher.speed_group(50, 60), tf.G5)
        self.assertEqual(publisher.speed_group(80, 60), tf.G5)
        self.assertEqual(publisher.speed_group(0, 60), tf.G0)

    def test_no_group_without_a_limit(self):
        self.assertIsNone(publisher.speed_group(30, 0))


class SmootherTest(unittest.TestCase):
    def test_median_of_recent_samples(self):
        s = publisher.Smoother(window_s=90)
        s.add(1000, {"A": 60.0, "B": 20.0})
        s.add(1030, {"A": 10.0})
        s.add(1060, {"A": 58.0})
        # One slow reading among three does not make a jam.
        self.assertEqual(s.speeds(1060), {"A": 58.0, "B": 20.0})
        # B has not been heard of for longer than the window.
        self.assertEqual(s.speeds(1091), {"A": 34.0})
        self.assertEqual(s.speeds(1200), {})

    def test_same_sample_twice_counts_once(self):
        s = publisher.Smoother(window_s=90)
        s.add(1000, {"A": 60.0})
        s.add(1000, {"A": 60.0})
        s.add(1030, {"A": 10.0})
        self.assertEqual(s.speeds(1030), {"A": 35.0})


MATCHING = {
    "S1": matcher.Station(60.0, [(10, 0, 2, False), (12, 5, 1, True)]),
    "S2": matcher.Station(60.0, [(10, 2, 4, False)]),
    "S3": matcher.Station(0.0, [(10, 6, 2, False)]),
}


def segment_values(runs):
    """What the app reads of decoded runs: per segment the value of the last run in the file."""
    values = {}
    for r in runs:
        for segment in range(r.first, r.first + r.count):
            values[(r.fid, r.reverse, segment)] = r.group
    return values


def crowd(fid, first, count, group, reverse=False):
    return tf.Run(fid, first, count, reverse, group, True)


class MergeCrowdTest(unittest.TestCase):
    def test_crowd_only(self):
        runs = [crowd(7, 0, 3, tf.G1), crowd(5, 2, 2, tf.G2, True)]
        self.assertEqual(publisher.merge_crowd([], runs), [crowd(5, 2, 2, tf.G2, True), crowd(7, 0, 3, tf.G1)])

    def test_feed_only(self):
        feed = [tf.Run(9, 0, 2, False, tf.G5), tf.Run(3, 4, 1, True, tf.G2)]
        self.assertEqual(publisher.merge_crowd(feed, []), sorted(feed))

    def test_the_feed_wins_segment_by_segment(self):
        merged = publisher.merge_crowd([tf.Run(10, 3, 3, False, tf.G2)], [crowd(10, 0, 10, tf.G1)])
        self.assertEqual(merged, [crowd(10, 0, 3, tf.G1), tf.Run(10, 3, 3, False, tf.G2), crowd(10, 6, 4, tf.G1)])

    def test_the_feed_wins_also_when_it_is_free(self):
        # A crowd jam never overrides a value of the official feed, not even "free".
        merged = publisher.merge_crowd([tf.Run(10, 0, 4, False, tf.G5)], [crowd(10, 2, 4, tf.G0)])
        self.assertEqual(merged, [tf.Run(10, 0, 4, False, tf.G5), crowd(10, 4, 2, tf.G0)])

    def test_a_closure_of_the_feed_stays(self):
        merged = publisher.merge_crowd([tf.Run(10, 1, 1, False, tf.TEMP_BLOCK)], [crowd(10, 0, 3, tf.G2)])
        closed = tf.Run(10, 1, 1, False, tf.TEMP_BLOCK)
        self.assertEqual(merged, [crowd(10, 0, 1, tf.G2), closed, crowd(10, 2, 1, tf.G2)])

    def test_directions_are_independent(self):
        merged = publisher.merge_crowd([tf.Run(10, 0, 2, False, tf.G3)], [crowd(10, 0, 2, tf.G1, True)])
        self.assertEqual(merged, [tf.Run(10, 0, 2, False, tf.G3), crowd(10, 0, 2, tf.G1, True)])

    def test_overlapping_feed_runs_keep_their_meaning_and_no_longer_overlap(self):
        # In the file a segment in two runs has the value of the later one.
        feed = [tf.Run(10, 0, 4, False, tf.G5), tf.Run(10, 2, 4, False, tf.G2), tf.Run(10, 6, 1, False, tf.G2)]
        merged = publisher.merge_crowd(feed, [crowd(10, 0, 9, tf.G1)])
        self.assertEqual(
            merged, [tf.Run(10, 0, 2, False, tf.G5), tf.Run(10, 2, 5, False, tf.G2), crowd(10, 7, 2, tf.G1)]
        )

    def test_consecutive_equal_segments_are_joined(self):
        merged = publisher.merge_crowd([], [crowd(10, 0, 2, tf.G1), crowd(10, 2, 3, tf.G1), crowd(10, 5, 1, tf.G2)])
        self.assertEqual(merged, [crowd(10, 0, 5, tf.G1), crowd(10, 5, 1, tf.G2)])
        # Not a crowd run with a feed run of the same group.
        merged = publisher.merge_crowd([tf.Run(10, 0, 2, False, tf.G1)], [crowd(10, 2, 2, tf.G1)])
        self.assertEqual(merged, [tf.Run(10, 0, 2, False, tf.G1), crowd(10, 2, 2, tf.G1)])

    def test_crowd_runs_that_are_not_jams_are_ignored(self):
        # A crowd run never closes a road, and "free" is not published.
        runs = [crowd(10, 0, 2, tf.G4), crowd(11, 0, 2, tf.G5), crowd(12, 0, 2, tf.TEMP_BLOCK), crowd(13, 0, 1, tf.G3)]
        self.assertEqual(publisher.merge_crowd([], runs), [crowd(13, 0, 1, tf.G3)])

    def test_crowd_run_beyond_the_feature_is_dropped(self):
        too_long = crowd(10, tf.MAX_SEGMENTS_IN_FEATURE - 1, 2, tf.G1)
        last = crowd(11, tf.MAX_SEGMENTS_IN_FEATURE - 1, 1, tf.G1)
        self.assertEqual(publisher.merge_crowd([], [too_long, last]), [last])

    def test_no_segment_in_two_runs_and_the_file_round_trips(self):
        feed = [tf.Run(10, 3, 3, False, tf.G2), tf.Run(10, 4, 4, False, tf.G0), tf.Run(12, 0, 1, True, tf.TEMP_BLOCK)]
        runs = [crowd(10, 0, 10, tf.G1), crowd(10, 8, 4, tf.G3), crowd(12, 0, 5, tf.G2, True), crowd(13, 1, 1, tf.G0)]
        merged = publisher.merge_crowd(feed, runs)
        seen = set()
        for r in merged:
            for segment in range(r.first, r.first + r.count):
                self.assertNotIn((r.fid, r.reverse, segment), seen)
                seen.add((r.fid, r.reverse, segment))
        self.assertEqual(tf.decode(tf.encode(merged, 1795806000)), merged)
        self.assertEqual(
            merged,
            [
                crowd(10, 0, 3, tf.G1),
                tf.Run(10, 3, 1, False, tf.G2),
                tf.Run(10, 4, 4, False, tf.G0),
                crowd(10, 8, 4, tf.G3),
                tf.Run(12, 0, 1, True, tf.TEMP_BLOCK),
                crowd(12, 1, 4, tf.G2, True),
                crowd(13, 1, 1, tf.G0),
            ],
        )

    def test_overlapping_feed_runs_are_resolved_as_in_the_file(self):
        # encode() sorts by (fid, reverse, first), and in the file the later run counts: G2 on 2..3, not G5.
        feed = [tf.Run(10, 2, 4, False, tf.G2), tf.Run(10, 0, 4, False, tf.G5)]
        alone = segment_values(tf.decode(tf.encode(feed)))
        merged = publisher.merge_crowd(feed, [crowd(20, 0, 2, tf.G1)])
        with_crowd = segment_values(tf.decode(tf.encode(merged)))
        self.assertEqual({k: v for k, v in with_crowd.items() if k[0] == 10}, alone)
        self.assertEqual(alone[(10, False, 2)], tf.G2)

    def test_merge_is_deterministic(self):
        feed = [tf.Run(10, 3, 3, False, tf.G2)]
        runs = [crowd(11, 0, 2, tf.G1), crowd(10, 0, 10, tf.G1)]
        self.assertEqual(publisher.merge_crowd(feed, runs), publisher.merge_crowd(feed, list(reversed(runs))))


class WriteFilesCrowdTest(unittest.TestCase):
    def test_crowd_runs_go_to_their_region(self):
        with tempfile.TemporaryDirectory() as out:
            regions = {(261110, "R"): MATCHING, (261110, "Other"): {}}
            jams = {(261110, "R"): [crowd(30, 0, 2, tf.G1)], (261110, "Unknown"): [crowd(31, 0, 1, tf.G1)]}
            self.assertEqual(publisher.write_files(regions, {"S2": 59.0}, out, 1795806010, jams), (2, 0))
            with open(os.path.join(out, "261110", "R.traffic"), "rb") as f:
                self.assertEqual(tf.decode(f.read()), [tf.Run(10, 2, 4, False, tf.G5), crowd(30, 0, 2, tf.G1)])
            with open(os.path.join(out, "261110", "Other.traffic"), "rb") as f:
                self.assertEqual(tf.decode(f.read()), [])

    def test_crowd_runs_are_left_out_rather_than_exceed_the_limit_of_the_app(self):
        feed = [tf.Run(10, 0, 3, False, tf.G2)]
        with mock.patch.object(tf, "MAX_SEGMENTS", 4):
            runs, problem = publisher.runs_with_crowd(feed, [crowd(11, 0, 2, tf.G1)])
            self.assertEqual(runs, feed)
            self.assertIn("4 segments", problem)
            one = crowd(11, 0, 1, tf.G1)
            self.assertEqual(publisher.runs_with_crowd(feed, [one]), (feed + [one], None))
            # Crowd runs that are not used do not count.
            self.assertEqual(publisher.runs_with_crowd(feed, [crowd(11, 0, 1, tf.G1), crowd(12, 0, 9, tf.G5)])[1], None)
        # Without crowd runs the runs of the feed are as they were.
        self.assertEqual(publisher.runs_with_crowd(feed, []), (feed, None))

    def test_the_bound_comes_before_the_work(self):
        # 100 runs of a whole feature each: refused without expanding a single segment.
        runs = [crowd(i, 0, tf.MAX_SEGMENTS_IN_FEATURE, tf.G1) for i in range(100)]
        started = time.monotonic()
        with mock.patch.object(publisher, "merge_crowd", side_effect=AssertionError("merged")):
            result, problem = publisher.runs_with_crowd([tf.Run(1, 0, 1, False, tf.G2)], runs)
        self.assertEqual(result, [tf.Run(1, 0, 1, False, tf.G2)])
        self.assertIsNotNone(problem)
        self.assertLess(time.monotonic() - started, 0.5)

    def test_largest_merge_is_quick(self):
        # Within MAX_SEGMENTS: whole features, and many short runs on top of each other.
        runs = [crowd(i, 0, tf.MAX_SEGMENTS_IN_FEATURE, tf.G1) for i in range(29)]
        runs += [crowd(99, i % 1000, 1 + i % 7, tf.G2) for i in range(20000)]
        started = time.monotonic()
        result, problem = publisher.runs_with_crowd([tf.Run(5, 100, 10, False, tf.G3)], runs)
        self.assertIsNone(problem)
        self.assertLess(time.monotonic() - started, 2.0)
        self.assertIn(tf.Run(5, 100, 10, False, tf.G3), result)

    def test_a_crowd_that_breaks_the_merge_leaves_the_feed_alone(self):
        feed = [tf.Run(10, 0, 3, False, tf.G2)]
        with mock.patch.object(publisher, "merge_crowd", side_effect=TypeError("bug")):
            runs, problem = publisher.runs_with_crowd(feed, [crowd(11, 0, 2, tf.G1)])
        self.assertEqual(runs, feed)
        self.assertIn("TypeError", problem)

class PublisherTest(unittest.TestCase):
    def test_runs(self):
        runs = publisher.build_runs(MATCHING, {"S1": 20.0, "S3": 50.0, "S9": 1.0})
        self.assertEqual(
            sorted(runs),
            [
                tf.Run(fid=10, first=0, count=2, reverse=False, group=tf.G3),
                tf.Run(fid=12, first=5, count=1, reverse=True, group=tf.G3),
            ],
        )

    def test_publish_writes_a_file_per_region(self):
        with tempfile.TemporaryDirectory() as out:
            regions = {(261110, "US_Minnesota_Minneapolis"): MATCHING, (261110, "US_Minnesota_North"): {}}
            publisher.publish(regions, {"S2": 59.0}, out)
            path = os.path.join(out, "261110", "US_Minnesota_Minneapolis.traffic")
            with open(path, "rb") as f:
                self.assertEqual(tf.decode(f.read()), [tf.Run(10, 2, 4, False, tf.G5)])
            with open(os.path.join(out, "261110", "US_Minnesota_North.traffic"), "rb") as f:
                self.assertEqual(tf.decode(f.read()), [])
            # Nothing but the published files is left in the directory.
            self.assertEqual(
                sorted(os.listdir(os.path.join(out, "261110"))),
                ["US_Minnesota_Minneapolis.traffic", "US_Minnesota_North.traffic"],
            )

    def test_unchanged_file_is_not_rewritten(self):
        with tempfile.TemporaryDirectory() as out:
            regions = {(261110, "R"): MATCHING}
            self.assertEqual(publisher.publish(regions, {"S2": 59.0}, out), 1)
            path = os.path.join(out, "261110", "R.traffic")
            os.utime(path, (1, 1))
            self.assertEqual(publisher.publish(regions, {"S2": 58.0}, out), 0)
            self.assertEqual(os.stat(path).st_mtime, 1)
            self.assertEqual(publisher.publish(regions, {"S2": 20.0}, out), 1)

    def test_file_says_when_it_was_made(self):
        # In steps of REFRESH_S, so that traffic that does not change is the same file for a while.
        self.assertEqual(publisher.REFRESH_S, 300)
        self.assertEqual(publisher.file_timestamp(1795806270.9), 1795806000)
        self.assertEqual(publisher.file_timestamp(1795806300), 1795806300)
        with tempfile.TemporaryDirectory() as out:
            regions = {(261110, "R"): MATCHING}
            path = os.path.join(out, "261110", "R.traffic")

            def stamp():
                with open(path, "rb") as f:
                    return tf.timestamp(f.read())

            self.assertEqual(publisher.write_files(regions, {"S2": 59.0}, out, 1795806010), (1, 0))
            self.assertEqual(stamp(), 1795806000)
            # The same traffic a minute later is the same file, and the web server says "not modified".
            self.assertEqual(publisher.write_files(regions, {"S2": 59.0}, out, 1795806070), (0, 0))
            # After REFRESH_S it is written again: the app takes traffic that is too old for none.
            self.assertEqual(publisher.write_files(regions, {"S2": 59.0}, out, 1795806300), (1, 0))
            self.assertEqual(stamp(), 1795806300)
            # Changed traffic is written at once, with the time of its step.
            self.assertEqual(publisher.write_files(regions, {"S2": 20.0}, out, 1795806330), (1, 0))
            self.assertEqual(stamp(), 1795806300)

    def test_load_regions(self):
        with tempfile.TemporaryDirectory() as d:
            os.makedirs(os.path.join(d, "261110"))
            with open(os.path.join(d, "261110", "US_Minnesota_Minneapolis.match.json"), "w") as f:
                f.write(matcher.to_json(MATCHING))
            with open(os.path.join(d, "261110", "notes.txt"), "w") as f:
                f.write("x")
            os.makedirs(os.path.join(d, "tmp"))
            regions = publisher.load_regions(d)
            self.assertEqual(list(regions), [(261110, "US_Minnesota_Minneapolis")])
            self.assertEqual(regions[(261110, "US_Minnesota_Minneapolis")], MATCHING)

    def test_one_region_failing_does_not_stop_the_others(self):
        with tempfile.TemporaryDirectory() as out:
            # A file where the directory of a map version should be, and a station the format cannot hold.
            with open(os.path.join(out, "100"), "w"):
                pass
            unencodable = {"S1": matcher.Station(60.0, [(10, 0, 0, False)])}
            regions = {(100, "A"): MATCHING, (200, "B"): unencodable, (200, "C"): MATCHING, (300, "D"): MATCHING}
            with self.assertLogs("traffic_server", "ERROR") as logs:
                self.assertEqual(publisher.publish(regions, {"S1": 20.0}, out), 2)
            self.assertEqual(len(logs.records), 2)
            self.assertEqual(sorted(os.listdir(os.path.join(out, "200"))), ["C.traffic"])
            self.assertEqual(os.listdir(os.path.join(out, "300")), ["D.traffic"])
            with self.assertLogs("traffic_server", "ERROR"):
                self.assertEqual(publisher.write_files(regions, {"S1": 20.0}, out), (0, 2))
            self.assertEqual([n for n in os.listdir(out) if n.startswith(".tmp-")], [])

    def test_remove_leftovers(self):
        with tempfile.TemporaryDirectory() as out:
            os.makedirs(os.path.join(out, "261110"))
            for name in (".tmp-a1", ".tmp-b2", ".heartbeat", os.path.join("261110", "R.traffic")):
                with open(os.path.join(out, name), "w"):
                    pass
            publisher.remove_leftovers(out)
            self.assertEqual(sorted(os.listdir(out)), [".heartbeat", "261110"])
            self.assertEqual(os.listdir(os.path.join(out, "261110")), ["R.traffic"])
            # The directory appears with the first file.
            publisher.remove_leftovers(os.path.join(out, "not there yet"))


class Stop(BaseException):
    """What a signal does to the loop."""


class LoopTest(unittest.TestCase):
    """The publisher with a feed and two clocks that the test controls."""

    T0 = 1795806270

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.out = tmp.name
        self.wall = float(self.T0)
        self.mono = 5000.0
        self.feed = []
        self.regions = {(261110, "R"): MATCHING, (261110, "Empty"): {}}
        self.pub = publisher.Publisher(
            self.regions, self.out, self.read, window_s=90, max_age_s=300, clock=lambda: self.wall, monotonic=lambda: self.mono
        )

    def read(self):
        answer = self.feed.pop(0) if self.feed else None
        if isinstance(answer, BaseException):
            raise answer
        return answer

    def advance(self, seconds):
        self.wall += seconds
        self.mono += seconds

    def cycle(self, *feed, seconds=30):
        """A cycle for each answer of the feed. Returns the warnings."""
        logged = []
        for answer in feed:
            self.advance(seconds)
            self.feed.append(answer)
            with self.assertLogs("traffic_server", "INFO") as logs:
                self.pub.cycle()
            logged += [r.getMessage() for r in logs.records if r.levelname != "INFO"]
        self.assertEqual(self.feed, [])
        return logged

    def published(self, region="R"):
        with open(os.path.join(self.out, "261110", region + ".traffic"), "rb") as f:
            return [r.group for r in tf.decode(f.read())]

    def test_median_of_recent_samples(self):
        self.assertEqual(self.cycle((self.T0, {"S2": 59.0})), [])
        self.assertEqual(self.published(), [tf.G5])
        # Of two samples, the middle between them.
        self.cycle((self.T0 + 30, {"S2": 5.0}))
        self.assertEqual(self.published(), [tf.G3])
        # One slow reading among three does not make a jam.
        self.cycle((self.T0 + 60, {"S2": 58.0}))
        self.assertEqual(self.published(), [tf.G5])
        self.assertEqual(self.published("Empty"), [])

    def test_old_feed_is_no_traffic(self):
        self.cycle((self.T0, {"S2": 20.0}))
        # Nothing new (None is "not modified"), a failure, the same sample again: the last one stays.
        self.assertEqual(self.cycle(*[None, OSError("timed out"), (self.T0, {"S2": 20.0})] * 3), ["No new sample: timed out"] * 3)
        self.assertEqual(self.mono, 5000 + 300)
        self.assertEqual(self.published(), [tf.G3])
        # The feed stopped: after five minutes there is no traffic instead of the last known one.
        warnings = self.cycle(None, None, (self.T0, {"S2": 20.0}), None)
        self.assertEqual(self.published(), [])
        self.assertEqual(len(warnings), 1, warnings)
        self.assertIn("300 s", warnings[0])
        # And it comes back.
        self.assertEqual(self.cycle((self.T0 + 450, {"S2": 20.0})), [])
        self.assertEqual(self.published(), [tf.G3])
        self.assertEqual(len(self.cycle(*[None] * 12)), 1)
        self.assertEqual(self.published(), [])

    def test_no_feed_from_the_start_is_reported(self):
        warnings = self.cycle(*[ValueError("Not XML")] * 12)
        self.assertEqual(len([w for w in warnings if "300 s" in w]), 1, warnings)
        self.assertEqual(self.published(), [])

    def test_sample_from_the_future_does_not_pin_the_output(self):
        self.cycle((self.T0, {"S2": 59.0}))
        warnings = self.cycle((self.T0 + 365 * 86400, {"S2": 5.0}))
        self.assertEqual(len(warnings), 1)
        self.assertIn("ahead", warnings[0])
        self.assertEqual(self.published(), [tf.G5])
        # The samples that follow are used, and their end is noticed.
        self.assertEqual(self.cycle((self.T0 + 60, {"S2": 20.0}), (self.T0 + 90, {"S2": 20.0})), [])
        self.assertEqual(self.published(), [tf.G3])
        self.cycle(*[None] * 11)
        self.assertEqual(self.published(), [])

    def test_feed_a_little_ahead_is_accepted(self):
        self.assertEqual(self.cycle((int(self.wall) + 30 + 120, {"S2": 20.0})), [])
        self.assertEqual(self.published(), [tf.G3])

    def test_older_sample_is_rejected(self):
        self.cycle((self.T0, {"S2": 59.0}))
        warnings = self.cycle((self.T0 - 30, {"S2": 5.0}))
        self.assertEqual(len(warnings), 1)
        self.assertIn("older", warnings[0])
        self.assertEqual(self.published(), [tf.G5])
        # It does not count as news from the feed either.
        self.cycle(*[(self.T0 - 30, {"S2": 5.0})] * 10)
        self.assertEqual(self.published(), [])

    def test_wrong_local_clock_does_not_empty_the_files(self):
        # This machine is an hour ahead of the feed.
        self.wall += 3600
        warnings = self.cycle(*[(self.T0 + 30 * i, {"S2": 20.0}) for i in range(20)])
        self.assertEqual(self.published(), [tf.G3])
        # Said once, not every cycle.
        self.assertEqual(len(warnings), 1, warnings)
        self.assertIn("behind", warnings[0])

    def test_step_of_the_local_clock(self):
        self.cycle((self.T0, {"S2": 20.0}))
        self.wall += 86400
        self.cycle(None)
        self.assertEqual(self.published(), [tf.G3])
        self.wall -= 2 * 86400
        self.cycle(None)
        self.assertEqual(self.published(), [tf.G3])

    def test_crowd_runs_are_merged_every_cycle(self):
        jams = {(261110, "Empty"): [crowd(30, 0, 2, tf.G1)]}
        self.pub = publisher.Publisher(
            self.regions, self.out, self.read, window_s=90, max_age_s=300, clock=lambda: self.wall,
            monotonic=lambda: self.mono, crowd=lambda now: jams if now == self.wall else {},
        )
        self.cycle((self.T0, {"S2": 20.0}))
        self.assertEqual(self.published("Empty"), [tf.G1])
        self.assertEqual(self.published(), [tf.G3])
        jams = {}
        self.cycle(None)
        self.assertEqual(self.published("Empty"), [])
        # Also when the feed has stopped.
        jams = {(261110, "R"): [crowd(30, 0, 2, tf.G2)]}
        self.cycle(*[None] * 11)
        self.assertEqual(self.published(), [tf.G2])
        # Not in the "no traffic" of the end.
        with self.assertLogs("traffic_server", "INFO"):
            self.pub.clear()
        self.assertEqual(self.published(), [])

    def test_heartbeat(self):
        path = os.path.join(self.out, ".heartbeat")
        self.cycle((self.T0, {"S2": 20.0}))
        os.utime(path, (1, 1))
        # Also when no file changed and when the feed is down: the publisher is alive and the files are right.
        self.cycle(None)
        self.assertGreater(os.stat(path).st_mtime, 1)
        os.utime(path, (1, 1))
        self.cycle(OSError("down"))
        self.assertGreater(os.stat(path).st_mtime, 1)

    def test_no_heartbeat_when_a_file_cannot_be_written(self):
        path = os.path.join(self.out, ".heartbeat")
        self.cycle((self.T0, {"S2": 20.0}))
        os.utime(path, (1, 1))
        self.regions[(1, "Broken")] = {"S2": matcher.Station(60.0, [(10, 0, 0, False)])}
        self.assertEqual(len(self.cycle((self.T0 + 30, {"S2": 5.0}))), 1)
        self.assertEqual(os.stat(path).st_mtime, 1)
        self.assertEqual(self.published(), [tf.G2])

    def test_loop_survives_every_failure_and_clears_the_files_at_the_end(self):
        good = (self.T0 + 500, {"S2": 20.0})
        self.feed = [
            (self.T0, {"S2": 59.0}),
            EOFError("Compressed file ended before the end-of-stream marker was reached"),
            http.client.IncompleteRead(b"half"),
            http.client.BadStatusLine("garbage"),
            http.client.LineTooLong("header line"),
            zlib.error("Error -3 while decompressing data"),
            OverflowError("Python int too large to convert to C long"),
            OSError("Connection reset by peer"),
            ValueError("Not XML"),
            RuntimeError("anything"),
            MemoryError(),
            (self.T0, None),
            "not a sample",
            (10**30, {"S2": 1.0}),
            (-(10**30), {"S2": 1.0}),
            good,
        ]
        cycles = len(self.feed)
        seen = []
        slept = []

        def sleep(seconds):
            slept.append(seconds)
            seen.append(self.published())
            if len(seen) == cycles + 2:
                raise Stop()
            self.advance(seconds)

        write_files = publisher.write_files

        def failing_once(*args):
            # Not only the feed: nothing that goes wrong in a cycle may end the loop.
            if len(seen) == cycles:
                raise RuntimeError("disk on fire")
            return write_files(*args)

        with mock.patch.object(publisher, "write_files", side_effect=failing_once):
            with self.assertLogs("traffic_server", "INFO"), self.assertRaises(Stop):
                self.pub.run(30, sleep=sleep)
        self.assertEqual(len(seen), cycles + 2)
        self.assertEqual(seen[0], [tf.G5])
        self.assertEqual(seen[cycles - 2], [])
        self.assertEqual(seen[cycles - 1], [tf.G3])
        self.assertEqual(seen[-1], [tf.G3])
        self.assertEqual(slept, [30] * (cycles + 2))
        # However the loop ends, it leaves "no traffic" behind, not the last jam.
        self.assertEqual(self.published(), [])
        self.assertEqual(self.published("Empty"), [])

    def test_sleep_is_by_the_monotonic_clock(self):
        slept = []

        def read():
            # A slow download, and a wall clock that steps back meanwhile.
            self.mono += 12
            self.wall -= 3600
            return None

        def sleep(seconds):
            slept.append(seconds)
            if len(slept) == 2:
                raise Stop()
            self.mono += 100

        pub = publisher.Publisher(self.regions, self.out, read, 90, 300, clock=lambda: self.wall, monotonic=lambda: self.mono)
        with self.assertLogs("traffic_server", "INFO"), self.assertRaises(Stop):
            pub.run(30, sleep=sleep)
        self.assertEqual(slept, [18, 18])

    def test_slow_cycle_still_pauses(self):
        slept = []

        def read():
            self.mono += 45
            return None

        def sleep(seconds):
            slept.append(seconds)
            raise Stop()

        pub = publisher.Publisher(self.regions, self.out, read, 90, 300, clock=lambda: self.wall, monotonic=lambda: self.mono)
        with self.assertLogs("traffic_server", "INFO"), self.assertRaises(Stop):
            pub.run(30, sleep=sleep)
        self.assertEqual(slept, [1.0])


if __name__ == "__main__":
    unittest.main()
