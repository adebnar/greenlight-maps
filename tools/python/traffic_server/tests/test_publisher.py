import http.client
import os
import tempfile
import time
import unittest
import zlib
from unittest import mock

from traffic_server import incident_files, incident_roads, incidents, matcher, mndot, publisher
from traffic_server import runs as traffic_runs
from traffic_server import incidents_format as inf
from traffic_server import traffic_format as tf


class SpeedGroupTest(unittest.TestCase):
    def test_thresholds_are_those_of_the_app(self):
        # libs/traffic/speed_groups.cpp: 8, 16, 33, 58 and 83 percent of the free-flow speed.
        self.assertEqual(traffic_runs.speed_group(4.8, 60), tf.G0)
        self.assertEqual(traffic_runs.speed_group(5, 60), tf.G1)
        self.assertEqual(traffic_runs.speed_group(9.6, 60), tf.G1)
        self.assertEqual(traffic_runs.speed_group(19, 60), tf.G2)
        self.assertEqual(traffic_runs.speed_group(30, 60), tf.G3)
        self.assertEqual(traffic_runs.speed_group(45, 60), tf.G4)
        self.assertEqual(traffic_runs.speed_group(50, 60), tf.G5)
        self.assertEqual(traffic_runs.speed_group(80, 60), tf.G5)
        self.assertEqual(traffic_runs.speed_group(0, 60), tf.G0)

    def test_no_group_without_a_limit(self):
        self.assertIsNone(traffic_runs.speed_group(30, 0))


class SmootherTest(unittest.TestCase):
    def test_median_of_recent_samples(self):
        s = traffic_runs.Smoother(window_s=90)
        s.add(1000, {"A": 60.0, "B": 20.0})
        s.add(1030, {"A": 10.0})
        s.add(1060, {"A": 58.0})
        # One slow reading among three does not make a jam.
        self.assertEqual(s.speeds(1060), {"A": 58.0, "B": 20.0})
        # B has not been heard of for longer than the window.
        self.assertEqual(s.speeds(1091), {"A": 34.0})
        self.assertEqual(s.speeds(1200), {})

    def test_same_sample_twice_counts_once(self):
        s = traffic_runs.Smoother(window_s=90)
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
        self.assertEqual(traffic_runs.merge_crowd([], runs), [crowd(5, 2, 2, tf.G2, True), crowd(7, 0, 3, tf.G1)])

    def test_feed_only(self):
        feed = [tf.Run(9, 0, 2, False, tf.G5), tf.Run(3, 4, 1, True, tf.G2)]
        self.assertEqual(traffic_runs.merge_crowd(feed, []), sorted(feed))

    def test_the_feed_wins_segment_by_segment(self):
        merged = traffic_runs.merge_crowd([tf.Run(10, 3, 3, False, tf.G2)], [crowd(10, 0, 10, tf.G1)])
        self.assertEqual(merged, [crowd(10, 0, 3, tf.G1), tf.Run(10, 3, 3, False, tf.G2), crowd(10, 6, 4, tf.G1)])

    def test_the_feed_wins_also_when_it_is_free(self):
        # A crowd jam never overrides a value of the official feed, not even "free".
        merged = traffic_runs.merge_crowd([tf.Run(10, 0, 4, False, tf.G5)], [crowd(10, 2, 4, tf.G0)])
        self.assertEqual(merged, [tf.Run(10, 0, 4, False, tf.G5), crowd(10, 4, 2, tf.G0)])

    def test_a_closure_of_the_feed_stays(self):
        merged = traffic_runs.merge_crowd([tf.Run(10, 1, 1, False, tf.TEMP_BLOCK)], [crowd(10, 0, 3, tf.G2)])
        closed = tf.Run(10, 1, 1, False, tf.TEMP_BLOCK)
        self.assertEqual(merged, [crowd(10, 0, 1, tf.G2), closed, crowd(10, 2, 1, tf.G2)])

    def test_directions_are_independent(self):
        merged = traffic_runs.merge_crowd([tf.Run(10, 0, 2, False, tf.G3)], [crowd(10, 0, 2, tf.G1, True)])
        self.assertEqual(merged, [tf.Run(10, 0, 2, False, tf.G3), crowd(10, 0, 2, tf.G1, True)])

    def test_overlapping_feed_runs_keep_their_meaning_and_no_longer_overlap(self):
        # In the file a segment in two runs has the value of the later one.
        feed = [tf.Run(10, 0, 4, False, tf.G5), tf.Run(10, 2, 4, False, tf.G2), tf.Run(10, 6, 1, False, tf.G2)]
        merged = traffic_runs.merge_crowd(feed, [crowd(10, 0, 9, tf.G1)])
        self.assertEqual(
            merged, [tf.Run(10, 0, 2, False, tf.G5), tf.Run(10, 2, 5, False, tf.G2), crowd(10, 7, 2, tf.G1)]
        )

    def test_consecutive_equal_segments_are_joined(self):
        merged = traffic_runs.merge_crowd([], [crowd(10, 0, 2, tf.G1), crowd(10, 2, 3, tf.G1), crowd(10, 5, 1, tf.G2)])
        self.assertEqual(merged, [crowd(10, 0, 5, tf.G1), crowd(10, 5, 1, tf.G2)])
        # Not a crowd run with a feed run of the same group.
        merged = traffic_runs.merge_crowd([tf.Run(10, 0, 2, False, tf.G1)], [crowd(10, 2, 2, tf.G1)])
        self.assertEqual(merged, [tf.Run(10, 0, 2, False, tf.G1), crowd(10, 2, 2, tf.G1)])

    def test_crowd_runs_that_are_not_jams_are_ignored(self):
        # A crowd run never closes a road, and "free" is not published.
        runs = [crowd(10, 0, 2, tf.G4), crowd(11, 0, 2, tf.G5), crowd(12, 0, 2, tf.TEMP_BLOCK), crowd(13, 0, 1, tf.G3)]
        self.assertEqual(traffic_runs.merge_crowd([], runs), [crowd(13, 0, 1, tf.G3)])

    def test_crowd_run_beyond_the_feature_is_dropped(self):
        too_long = crowd(10, tf.MAX_SEGMENTS_IN_FEATURE - 1, 2, tf.G1)
        last = crowd(11, tf.MAX_SEGMENTS_IN_FEATURE - 1, 1, tf.G1)
        self.assertEqual(traffic_runs.merge_crowd([], [too_long, last]), [last])

    def test_no_segment_in_two_runs_and_the_file_round_trips(self):
        feed = [tf.Run(10, 3, 3, False, tf.G2), tf.Run(10, 4, 4, False, tf.G0), tf.Run(12, 0, 1, True, tf.TEMP_BLOCK)]
        runs = [crowd(10, 0, 10, tf.G1), crowd(10, 8, 4, tf.G3), crowd(12, 0, 5, tf.G2, True), crowd(13, 1, 1, tf.G0)]
        merged = traffic_runs.merge_crowd(feed, runs)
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
        merged = traffic_runs.merge_crowd(feed, [crowd(20, 0, 2, tf.G1)])
        with_crowd = segment_values(tf.decode(tf.encode(merged)))
        self.assertEqual({k: v for k, v in with_crowd.items() if k[0] == 10}, alone)
        self.assertEqual(alone[(10, False, 2)], tf.G2)

    def test_merge_is_deterministic(self):
        feed = [tf.Run(10, 3, 3, False, tf.G2)]
        runs = [crowd(11, 0, 2, tf.G1), crowd(10, 0, 10, tf.G1)]
        self.assertEqual(traffic_runs.merge_crowd(feed, runs), traffic_runs.merge_crowd(feed, list(reversed(runs))))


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
            runs, problem = traffic_runs.runs_with_crowd(feed, [crowd(11, 0, 2, tf.G1)])
            self.assertEqual(runs, feed)
            self.assertIn("4 segments", problem)
            one = crowd(11, 0, 1, tf.G1)
            self.assertEqual(traffic_runs.runs_with_crowd(feed, [one]), (feed + [one], None))
            # Crowd runs that are not used do not count.
            self.assertEqual(traffic_runs.runs_with_crowd(feed, [crowd(11, 0, 1, tf.G1), crowd(12, 0, 9, tf.G5)])[1], None)
        # Without crowd runs the runs of the feed are as they were.
        self.assertEqual(traffic_runs.runs_with_crowd(feed, []), (feed, None))

    def test_the_bound_comes_before_the_work(self):
        # 100 runs of a whole feature each: refused without expanding a single segment.
        runs = [crowd(i, 0, tf.MAX_SEGMENTS_IN_FEATURE, tf.G1) for i in range(100)]
        started = time.monotonic()
        with mock.patch.object(traffic_runs, "merge_crowd", side_effect=AssertionError("merged")):
            result, problem = traffic_runs.runs_with_crowd([tf.Run(1, 0, 1, False, tf.G2)], runs)
        self.assertEqual(result, [tf.Run(1, 0, 1, False, tf.G2)])
        self.assertIsNotNone(problem)
        self.assertLess(time.monotonic() - started, 0.5)

    def test_largest_merge_is_quick(self):
        # Within MAX_SEGMENTS (243,847 of 262,144): whole features, and many short runs on top of each other.
        runs = [crowd(i, 0, tf.MAX_SEGMENTS_IN_FEATURE, tf.G1) for i in range(5)]
        runs += [crowd(99, i % 1000, 1 + i % 7, tf.G2) for i in range(20000)]
        started = time.monotonic()
        result, problem = traffic_runs.runs_with_crowd([tf.Run(5, 100, 10, False, tf.G3)], runs)
        self.assertIsNone(problem)
        self.assertLess(time.monotonic() - started, 2.0)
        self.assertIn(tf.Run(5, 100, 10, False, tf.G3), result)

    def test_a_crowd_that_breaks_the_merge_leaves_the_feed_alone(self):
        feed = [tf.Run(10, 0, 3, False, tf.G2)]
        with mock.patch.object(traffic_runs, "merge_crowd", side_effect=TypeError("bug")):
            runs, problem = traffic_runs.runs_with_crowd(feed, [crowd(11, 0, 2, tf.G1)])
        self.assertEqual(runs, feed)
        self.assertIn("TypeError", problem)

def closing(fid, index, direction=0, closes=True):
    return inf.Entry(0, 45.0, -93.0, (fid, index, direction), closes, 1000, (2, 2), "", "", "", "")


class WithClosuresTest(unittest.TestCase):
    def test_a_closure_is_one_segment_that_wins_over_feed_and_crowd(self):
        runs = [tf.Run(10, 0, 10, False, tf.G2), tf.Run(10, 0, 10, True, tf.G5), crowd(11, 3, 2, tf.G1)]
        got = traffic_runs.with_closures(runs, [closing(10, 4), closing(11, 4), closing(12, 0, 1),
                                             closing(10, 7, closes=False)])
        self.assertEqual(sorted(got), sorted([
            tf.Run(10, 0, 4, False, tf.G2), tf.Run(10, 4, 1, False, tf.TEMP_BLOCK), tf.Run(10, 5, 5, False, tf.G2),
            tf.Run(10, 0, 10, True, tf.G5),
            tf.Run(11, 3, 1, False, tf.G1, True), tf.Run(11, 4, 1, False, tf.TEMP_BLOCK),
            tf.Run(12, 0, 1, True, tf.TEMP_BLOCK),
        ]))
        values = segment_values(tf.decode(tf.encode(got)))
        self.assertEqual(values[(10, False, 4)], tf.TEMP_BLOCK)
        self.assertEqual(values[(10, False, 3)], tf.G2)

    def test_without_closures_the_runs_are_as_they_were(self):
        runs = [tf.Run(10, 0, 10, False, tf.G2)]
        self.assertIs(traffic_runs.with_closures(runs, []), runs)
        self.assertIs(traffic_runs.with_closures(runs, [closing(10, 1, closes=False)]), runs)

    def test_the_same_closure_twice_is_one_run(self):
        self.assertEqual(traffic_runs.with_closures([], [closing(5, 1), closing(5, 1)]), [tf.Run(5, 1, 1, False,
                                                                                              tf.TEMP_BLOCK)])


class TrafficFileTest(unittest.TestCase):
    """A region near tf.MAX_SEGMENTS still gets a file the app takes: the crowd gives way first, then the closures."""

    def file(self, feed_segments, crowd_runs, entries):
        matching = {"S1": matcher.Station(60.0, [(10, 0, feed_segments, False)])}
        with mock.patch.object(tf, "MAX_SEGMENTS", 4):
            got = traffic_runs.traffic_file(matching, {"S1": 20.0}, crowd_runs, entries, 1000, "R")
            self.assertEqual(tf.decode(got.data), sorted(got.runs, key=lambda r: (r.fid, r.reverse, r.first)))
            self.assertLessEqual(sum(r.count for r in got.runs), 4)
        return got

    def test_within_the_bound_all_of_it(self):
        got = self.file(3, [crowd(11, 0, 1, tf.G1)], [closing(10, 1)])
        self.assertEqual((got.crowd_problem, got.closure_problem), (None, None))
        self.assertIn(tf.Run(11, 0, 1, False, tf.G1, True), got.runs)
        self.assertIn(tf.Run(10, 1, 1, False, tf.TEMP_BLOCK), got.runs)

    def test_the_crowd_gives_way_to_a_closure(self):
        with self.assertLogs(traffic_runs.log, "WARNING"):
            got = self.file(3, [crowd(11, 0, 1, tf.G1)], [closing(12, 0)])
        self.assertIn("4 segments", got.crowd_problem)
        self.assertIsNone(got.closure_problem)
        self.assertEqual(sorted(got.runs), [tf.Run(10, 0, 3, False, tf.G3), tf.Run(12, 0, 1, False, tf.TEMP_BLOCK)])

    def test_closures_beyond_the_bound_are_left_out(self):
        with self.assertLogs(traffic_runs.log, "WARNING"):
            got = self.file(4, [], [closing(12, 0)])
        self.assertEqual((got.runs, got.closure_problem), ([tf.Run(10, 0, 4, False, tf.G3)], "TooManySegments"))
        # And with crowd runs that fit without the closures, those are kept.
        with self.assertLogs(traffic_runs.log, "WARNING"):
            got = self.file(3, [crowd(11, 0, 1, tf.G1)], [closing(12, 0), closing(13, 0)])
        self.assertEqual((got.crowd_problem, got.closure_problem), (None, "TooManySegments"))
        self.assertIn(tf.Run(11, 0, 1, False, tf.G1, True), got.runs)


def chain(*stations):
    """A corridor as the matcher describes it: (id, limit, metres from the start) in the order of travel, None for
    a break. Station i has the segments 10 i to 10 i + 9 of feature 10."""
    matching = {}
    pieces = [[]]
    for station in stations:
        if station is None:
            pieces.append([])
        else:
            pieces[-1].append(station)
    index = 0
    for piece in pieces:
        for i, (sid, limit, at) in enumerate(piece):
            up = (piece[i - 1][0], at - piece[i - 1][2]) if i else None
            down = (piece[i + 1][0], piece[i + 1][2] - at) if i + 1 < len(piece) else None
            matching[sid] = matcher.Station(limit, [(10, 10 * index, 10, False)], (up, down))
            index += 1
    return matching


class EstimatesTest(unittest.TestCase):
    """A station without a speed takes the value between its neighbours with one, both within FILL_MAX_M."""

    def test_the_constant(self):
        self.assertEqual(traffic_runs.FILL_MAX_M, 2000)

    def test_halfway_between_two_stations_it_is_the_mean_of_their_fractions(self):
        m = chain(("A", 60.0, 0), ("D", 60.0, 800), ("B", 60.0, 1600))
        # 45 mph of 60.
        self.assertEqual(traffic_runs.estimates(m, {"A": 30.0, "B": 60.0}), {"D": traffic_runs.speed_group(45.0, 60.0)})
        self.assertEqual(traffic_runs.speed_group(45.0, 60.0), tf.G4)

    def test_it_leans_to_the_nearer_station(self):
        speeds = {"A": 6.0, "B": 60.0}
        # 10 % and 100 %: 55 % halfway, 32.5 % at 500 m from the slow one, 77.5 % at 500 m from the fast one.
        self.assertEqual(traffic_runs.estimates(chain(("A", 60.0, 0), ("D", 60.0, 1000), ("B", 60.0, 2000)), speeds),
                         {"D": tf.G3})
        self.assertEqual(traffic_runs.estimates(chain(("A", 60.0, 0), ("D", 60.0, 500), ("B", 60.0, 2000)), speeds),
                         {"D": tf.G2})
        self.assertEqual(traffic_runs.estimates(chain(("A", 60.0, 0), ("D", 60.0, 1500), ("B", 60.0, 2000)), speeds),
                         {"D": tf.G4})

    def test_every_station_counts_by_its_own_limit(self):
        # Both neighbours at their limit of 30: the station is at its own of 70, not at 30 of 70 (G3).
        m = chain(("A", 30.0, 0), ("D", 70.0, 500), ("B", 30.0, 1000))
        self.assertEqual(traffic_runs.estimates(m, {"A": 30.0, "B": 30.0}), {"D": tf.G5})
        # 50 % of 70 and 100 % of 40 are 75 % of 60.
        m = chain(("A", 70.0, 0), ("D", 60.0, 500), ("B", 40.0, 1000))
        self.assertEqual(traffic_runs.estimates(m, {"A": 35.0, "B": 40.0}), {"D": tf.G4})

    def test_one_side_is_not_enough(self):
        m = chain(("A", 60.0, 0), ("D", 60.0, 500), ("B", 60.0, 1000))
        self.assertEqual(traffic_runs.estimates(m, {"A": 30.0}), {})
        self.assertEqual(traffic_runs.estimates(m, {"B": 30.0}), {})
        self.assertEqual(traffic_runs.estimates(m, {}), {})
        # At the end of the corridor there is no other side.
        self.assertEqual(traffic_runs.estimates(chain(("D", 60.0, 0), ("B", 60.0, 500)), {"B": 30.0}), {})

    def test_a_side_farther_than_the_reach_is_none(self):
        speeds = {"A": 30.0, "B": 30.0}
        at_the_reach = chain(("A", 60.0, 0), ("D", 60.0, 2000), ("B", 60.0, 4000))
        self.assertEqual(traffic_runs.estimates(at_the_reach, speeds), {"D": tf.G3})
        self.assertEqual(traffic_runs.estimates(chain(("A", 60.0, 0), ("D", 60.0, 2001), ("B", 60.0, 2500)), speeds), {})
        self.assertEqual(traffic_runs.estimates(chain(("A", 60.0, 0), ("D", 60.0, 500), ("B", 60.0, 2501)), speeds), {})

    def test_two_in_a_row_are_estimated_from_the_same_two_stations(self):
        m = chain(("A", 60.0, 0), ("D1", 60.0, 500), ("D2", 60.0, 1500), ("B", 60.0, 2000))
        # 10 % and 100 %: 32.5 % at 500 m from the slow one, 77.5 % at 500 m from the fast one.
        self.assertEqual(traffic_runs.estimates(m, {"A": 6.0, "B": 60.0}), {"D1": tf.G2, "D2": tf.G4})

    def test_in_a_row_each_needs_both_within_the_reach(self):
        m = chain(("A", 60.0, 0), ("D1", 60.0, 900), ("D2", 60.0, 2100), ("B", 60.0, 3000))
        self.assertEqual(traffic_runs.estimates(m, {"A": 30.0, "B": 30.0}), {})
        m = chain(("A", 60.0, 0), ("D1", 60.0, 900), ("D2", 60.0, 1900), ("B", 60.0, 3000))
        self.assertEqual(traffic_runs.estimates(m, {"A": 30.0, "B": 30.0}), {"D2": tf.G3})

    def test_the_chain_stops_at_a_break(self):
        m = chain(("A", 60.0, 0), ("D1", 60.0, 500), None, ("D2", 60.0, 1000), ("B", 60.0, 1500))
        self.assertEqual(traffic_runs.estimates(m, {"A": 30.0, "B": 30.0}), {})

    def test_a_station_without_a_limit_has_no_value_and_gets_none(self):
        m = chain(("A", 60.0, 0), ("Z", 0.0, 500), ("D", 60.0, 1000), ("B", 60.0, 1500))
        # Z has a speed, but no group: it is passed over as one without, and nothing is estimated for it.
        self.assertEqual(traffic_runs.estimates(m, {"A": 30.0, "Z": 50.0, "B": 30.0}), {"D": tf.G3})

    def test_a_station_with_a_speed_is_not_estimated(self):
        m = chain(("A", 60.0, 0), ("D", 60.0, 500), ("B", 60.0, 1000))
        self.assertEqual(traffic_runs.estimates(m, {"A": 30.0, "D": 3.0, "B": 30.0}), {})

    def test_a_matching_without_neighbours_estimates_nothing(self):
        self.assertEqual(traffic_runs.estimates(MATCHING, {"S1": 30.0, "S3": 30.0}), {})

    def test_a_broken_chain_ends(self):
        class Counted(dict):
            """A matching that fails the test, rather than let it hang, when it is asked without end."""
            asked = 0

            def get(self, key, default=None):
                self.asked += 1
                assert self.asked < 1000, "the walk along the neighbours does not end"
                return super().get(key, default)

        m = Counted(chain(("A", 60.0, 0), ("D", 60.0, 500), ("B", 60.0, 1000)))
        # A neighbour the file does not have, and neighbours that are each other's at no distance.
        m["D"] = m["D"]._replace(near=(("A", 500), ("X", 100)))
        self.assertEqual(traffic_runs.estimates(m, {"A": 30.0, "B": 30.0}), {})
        m["D"] = m["D"]._replace(near=(("A", 500), ("D2", 0)))
        m["D2"] = matcher.Station(60.0, [(11, 0, 1, False)], (("D", 0), ("D", 0)))
        self.assertEqual(traffic_runs.estimates(m, {"A": 30.0, "B": 30.0}), {})
        self.assertGreater(m.asked, 0)

    def test_the_estimate_is_never_outside_its_two_stations(self):
        m = chain(("A", 60.0, 0), ("D", 60.0, 500), ("B", 60.0, 1000))
        # Distances no matcher writes: by the formula 25 % (G2), below both the 50 % and the 100 %.
        m["D"] = m["D"]._replace(near=(("A", -500), ("B", 1500)))
        self.assertEqual(traffic_runs.estimates(m, {"A": 30.0, "B": 60.0}), {"D": tf.G3})
        m["D"] = m["D"]._replace(near=(("A", 1500), ("B", -500)))
        self.assertEqual(traffic_runs.estimates(m, {"A": 30.0, "B": 60.0}), {"D": tf.G5})

    def test_the_two_stations_are_two(self):
        m = chain(("A", 60.0, 0), ("D", 60.0, 500), ("B", 60.0, 1000))
        m["D"] = m["D"]._replace(near=(("A", 500), ("A", 500)))
        self.assertEqual(traffic_runs.estimates(m, {"A": 30.0, "B": 30.0}), {})
        # Also at the end of a walk over stations without a speed.
        m = chain(("A", 60.0, 0), ("D1", 60.0, 500), ("D2", 60.0, 1000), ("B", 60.0, 1500))
        m["D2"] = m["D2"]._replace(near=(("D1", 500), ("A", 100)))
        self.assertEqual(traffic_runs.estimates(m, {"A": 30.0, "B": 30.0}), {})

    def test_stations_at_the_same_place(self):
        # No distance to either side: the mean of the two.
        m = chain(("A", 60.0, 0), ("D", 60.0, 0), ("B", 60.0, 0))
        self.assertEqual(traffic_runs.estimates(m, {"A": 6.0, "B": 60.0}), {"D": tf.G3})

    def test_a_station_without_segments_is_not_estimated(self):
        m = chain(("A", 60.0, 0), ("D", 60.0, 500), ("B", 60.0, 1000))
        m["D"] = m["D"]._replace(runs=[])
        self.assertEqual(traffic_runs.estimates(m, {"A": 30.0, "B": 30.0}), {})
        self.assertEqual(traffic_runs.traffic_file(m, {"A": 30.0, "B": 30.0}, [], None, 1000, "R").filled_stations, 0)


class FillTest(unittest.TestCase):
    """Per segment: the value of the feed, then that of the crowd, then the estimate; a closure wins over all."""

    def setUp(self):
        # Station i has the segments 10 i to 10 i + 9 of feature 10. D is at 55 % of its limit: G3.
        self.matching = chain(("A", 60.0, 0), ("D", 60.0, 1000), ("B", 60.0, 2000))
        self.speeds = {"A": 6.0, "B": 60.0}

    def file(self, crowd_runs=(), entries=None, speeds=None, matching=None):
        return traffic_runs.traffic_file(matching or self.matching, self.speeds if speeds is None else speeds,
                                         list(crowd_runs), entries, 1795806000, "R")

    def test_the_estimate_fills_the_segments_of_the_station(self):
        got = self.file()
        self.assertEqual(tf.decode(got.data), [tf.Run(10, 0, 10, False, tf.G1), tf.Run(10, 10, 10, False, tf.G3),
                                               tf.Run(10, 20, 10, False, tf.G5)])
        self.assertEqual(got.filled_stations, 1)

    def test_a_measured_value_stays(self):
        # A matching that gives a segment of D to A as well: what is measured there is not replaced.
        self.matching["A"] = self.matching["A"]._replace(runs=[(10, 0, 12, False)])
        values = segment_values(tf.decode(self.file().data))
        self.assertEqual([values[(10, False, i)] for i in (9, 10, 11, 12, 19)], [tf.G1, tf.G1, tf.G1, tf.G3, tf.G3])

    def test_a_crowd_value_stands_and_the_estimate_fills_the_rest(self):
        got = self.file([crowd(10, 12, 3, tf.G0), crowd(10, 28, 1, tf.G0)])
        self.assertEqual(tf.decode(got.data), [
            tf.Run(10, 0, 10, False, tf.G1), tf.Run(10, 10, 2, False, tf.G3), crowd(10, 12, 3, tf.G0),
            tf.Run(10, 15, 5, False, tf.G3), tf.Run(10, 20, 10, False, tf.G5)])
        self.assertEqual((got.crowd_problem, got.filled_stations), (None, 1))

    def test_a_crowd_run_that_is_not_used_does_not_keep_the_estimate_away(self):
        # "Free" of the crowd is not published.
        values = segment_values(tf.decode(self.file([crowd(10, 12, 3, tf.G5)]).data))
        self.assertEqual(values[(10, False, 13)], tf.G3)

    def test_a_closure_closes_an_estimated_segment(self):
        got = self.file([], [closing(10, 14)])
        self.assertEqual(sorted(tf.decode(got.data)), sorted([
            tf.Run(10, 0, 10, False, tf.G1), tf.Run(10, 10, 4, False, tf.G3), tf.Run(10, 14, 1, False, tf.TEMP_BLOCK),
            tf.Run(10, 15, 5, False, tf.G3), tf.Run(10, 20, 10, False, tf.G5)]))
        self.assertIsNone(got.closure_problem)

    def test_stations_are_counted_not_segments(self):
        m = chain(("A", 60.0, 0), ("D1", 60.0, 500), ("D2", 60.0, 1000), ("B", 60.0, 1500), ("D3", 60.0, 1600))
        got = self.file(matching=m)
        self.assertEqual(got.filled_stations, 2)
        self.assertEqual(sum(r.count for r in got.runs), 40)

    def test_estimates_are_left_out_rather_than_exceed_the_limit_of_the_app(self):
        with mock.patch.object(tf, "MAX_SEGMENTS", 29), self.assertLogs(traffic_runs.log, "WARNING") as logs:
            got = self.file()
        self.assertIn("R: no estimates", logs.output[0])
        self.assertEqual(tf.decode(got.data), [tf.Run(10, 0, 10, False, tf.G1), tf.Run(10, 20, 10, False, tf.G5)])
        self.assertEqual(got.filled_stations, 0)

    FEED = [tf.Run(10, 0, 10, False, tf.G1), tf.Run(10, 20, 10, False, tf.G5)]
    ESTIMATE = tf.Run(10, 10, 10, False, tf.G3)
    CLOSED = tf.Run(12, 0, 1, False, tf.TEMP_BLOCK)

    def at_the_limit(self, limit, crowd_runs, entries):
        """The file with the limit of the app at |limit| segments: 20 of the feed, 10 estimated."""
        with mock.patch.object(tf, "MAX_SEGMENTS", limit), self.assertLogs(traffic_runs.log, "WARNING") as logs:
            got = self.file(crowd_runs, entries)
            self.assertLessEqual(sum(r.count for r in got.runs), limit)
            self.assertEqual(tf.decode(got.data), sorted(got.runs, key=lambda r: (r.fid, r.reverse, r.first)))
        return got, logs.output

    def test_beyond_the_limit_the_estimates_give_way_to_a_closure(self):
        got, logs = self.at_the_limit(30, [], [closing(12, 0)])
        self.assertEqual(sorted(got.runs), sorted(self.FEED + [self.CLOSED]))
        self.assertEqual((got.crowd_problem, got.closure_problem, got.filled_stations), (None, None, 0))
        self.assertEqual(logs, ["WARNING:traffic_server.runs:R: no estimates: with them and the closures more than "
                                "30 segments"])

    def test_beyond_the_limit_the_estimates_give_way_before_the_crowd(self):
        jam = crowd(11, 0, 1, tf.G1)
        got, logs = self.at_the_limit(31, [jam], [closing(12, 0)])
        self.assertEqual(sorted(got.runs), sorted(self.FEED + [jam, self.CLOSED]))
        self.assertEqual((got.crowd_problem, got.closure_problem, got.filled_stations), (None, None, 0))
        # Without the closure all of it fits.
        with mock.patch.object(tf, "MAX_SEGMENTS", 31):
            got = self.file([jam], [])
        self.assertEqual(sorted(got.runs), sorted(self.FEED + [self.ESTIMATE, jam]))
        self.assertEqual(got.filled_stations, 1)
        # And the crowd comes before the estimates when only one of the two fits.
        got, logs = self.at_the_limit(21, [jam], None)
        self.assertEqual(sorted(got.runs), sorted(self.FEED + [jam]))
        self.assertEqual((got.crowd_problem, got.filled_stations), (None, 0))

    def test_beyond_the_limit_the_crowd_gives_way_after_the_estimates(self):
        got, logs = self.at_the_limit(22, [crowd(11, 0, 1, tf.G1)], [closing(12, 0), closing(13, 0)])
        self.assertEqual(sorted(got.runs), sorted(self.FEED + [self.CLOSED, tf.Run(13, 0, 1, False, tf.TEMP_BLOCK)]))
        self.assertIn("22 segments", got.crowd_problem)
        self.assertEqual((got.closure_problem, got.filled_stations), (None, 0))

    def test_estimates_that_were_not_there_are_not_said_to_be_left_out(self):
        self.speeds = {"A": 6.0, "D": 33.0, "B": 60.0}
        got, logs = self.at_the_limit(31, [crowd(11, 0, 1, tf.G1)], [closing(12, 0)])
        self.assertEqual(sorted(got.runs), sorted(self.FEED + [self.ESTIMATE, self.CLOSED]))
        self.assertEqual(logs, ["WARNING:traffic_server.runs:R: crowd runs left out: with them and the closures more "
                                "than 31 segments"])

    def test_closures_that_fit_with_nothing_give_up_and_the_rest_stays(self):
        got, logs = self.at_the_limit(31, [crowd(11, 0, 1, tf.G1)], [closing(12, i) for i in range(12)])
        self.assertEqual(sorted(got.runs), sorted(self.FEED + [self.ESTIMATE, crowd(11, 0, 1, tf.G1)]))
        self.assertEqual((got.crowd_problem, got.closure_problem, got.filled_stations), (None, "TooManySegments", 1))

    def test_estimates_that_fail_leave_the_file_as_without(self):
        without = {s: st._replace(near=None) for s, st in self.matching.items()}
        expected = self.file([crowd(11, 0, 1, tf.G1)], [closing(10, 14), closing(10, 3)], matching=without)
        for name in ("estimates", "filled"):
            with self.subTest(name=name):
                with mock.patch.object(traffic_runs, name, side_effect=RuntimeError("bug")), \
                        self.assertLogs(traffic_runs.log, "WARNING") as logs:
                    got = self.file([crowd(11, 0, 1, tf.G1)], [closing(10, 14), closing(10, 3)])
                self.assertEqual(logs.output, ["WARNING:traffic_server.runs:R: no estimates: RuntimeError"])
                self.assertEqual((got.runs, got.data), (expected.runs, expected.data))
                self.assertEqual((got.crowd_problem, got.closure_problem, got.filled_stations), (None, None, 0))

    def test_a_broken_matching_fails_as_it_does_without_estimates(self):
        for broken in ((10, 30, 0, False), (10, -1, 2, False), (10, tf.MAX_SEGMENTS_IN_FEATURE, 1, False)):
            with self.subTest(broken=broken):
                # Of a station with a speed: its run is refused, with and without a station to estimate.
                self.matching["B"] = self.matching["B"]._replace(runs=[broken])
                without = {s: st._replace(near=None) for s, st in self.matching.items()}
                with self.assertRaises(ValueError):
                    self.file(matching=without)
                with self.assertRaises(ValueError), self.assertLogs(traffic_runs.log, "WARNING"):
                    self.file()
                with self.assertRaises(ValueError):
                    traffic_runs.filled([tf.Run(*broken, tf.G1)], [self.ESTIMATE])
                with self.assertRaises(ValueError):
                    traffic_runs.filled(self.FEED, [tf.Run(*broken, tf.G3)])
                with self.assertRaises(ValueError):
                    traffic_runs.merge_crowd([tf.Run(*broken, tf.G1)], [crowd(11, 0, 1, tf.G1)])

    def test_feed_runs_that_share_a_segment_count_as_the_app_reads_them(self):
        # Without crowd runs the runs of the feed come as the matching has them: here the later run of the file
        # (from segment 4) first. The app takes the later one for the segments 4 and 5, with and without estimates.
        self.matching = {"B2": matcher.Station(60.0, [(10, 4, 6, False)]),
                         "A2": matcher.Station(60.0, [(10, 0, 6, False)]), **self.matching}
        self.matching["A"] = self.matching["A"]._replace(runs=[(11, 0, 10, False)])
        speeds = {**self.speeds, "A2": 6.0, "B2": 60.0}
        without = {s: st._replace(near=None) for s, st in self.matching.items()}
        before = segment_values(tf.decode(self.file(speeds=speeds, matching=without).data))
        got = self.file(speeds=speeds)
        values = segment_values(tf.decode(got.data))
        self.assertEqual(got.filled_stations, 1)
        self.assertEqual([values[(10, False, i)] for i in (3, 4, 5, 6)], [tf.G1, tf.G5, tf.G5, tf.G5])
        self.assertEqual({k: v for k, v in values.items() if k in before}, before)
        self.assertEqual(values[(10, False, 12)], tf.G3)


class NothingToFillTest(unittest.TestCase):
    """Without a station to estimate the file is, byte for byte, what the code before the estimates wrote: the
    bytes here are of that code."""

    RUNS = {"S1": [(10, 0, 2, False), (12, 5, 1, True)], "S2": [(10, 2, 4, False)], "S3": [(10, 6, 2, False)]}
    CROWD = [crowd(10, 3, 2, tf.G1), crowd(30, 0, 2, tf.G2)]
    ALL = {"S1": 20.0, "S2": 31.0, "S3": 50.0}

    def matching(self, near):
        m = {sid: matcher.Station(55.0 if sid == "S3" else 60.0, runs) for sid, runs in self.RUNS.items()}
        if near:
            m["S1"] = m["S1"]._replace(near=(None, ("S2", 500)))
            m["S2"] = m["S2"]._replace(near=(("S1", 500), ("S3", 500)))
            m["S3"] = m["S3"]._replace(near=(("S2", 500), None))
        return m

    def data(self, near, speeds, crowd_runs, entries):
        got = traffic_runs.traffic_file(self.matching(near), speeds, crowd_runs, entries, 1795806000, "R")
        self.assertEqual(got.filled_stations, 0)
        return got.data.hex()

    def test_a_match_file_without_neighbours(self):
        # S2 has no speed, and stays without a value.
        self.assertEqual(self.data(False, {"S1": 20.0, "S3": 50.0}, self.CROWD, [closing(10, 7)]),
                         "78da63deb06cf90d36362e0646660666464e0636065606760636265606612106462e005655034f")

    def test_no_station_without_a_speed(self):
        for near in (False, True):
            self.assertEqual(self.data(near, self.ALL, self.CROWD, [closing(10, 7)]),
                             "78da63deb06cf90d36562e0656660636065606760636265606612106462e0049d80345")
            self.assertEqual(self.data(near, self.ALL, [], None),
                             "78da63deb06cf90d36162e064666062666660636465626560661003c75031f")

    def test_the_runs_of_the_feed_are_the_same_list(self):
        with mock.patch.object(traffic_runs, "merge_crowd", side_effect=AssertionError("merged")):
            got = traffic_runs.traffic_file(self.matching(True), self.ALL, [], None, 1795806000, "R")
        self.assertEqual(got.runs, traffic_runs.build_runs(self.matching(True), self.ALL))


T_INC = 1795806010


def feed_incident(name="i1", lanes=(2, 2), lane_code="Mainline", north_m=2.0, reported=T_INC - 600):
    # On the second segment of INCIDENT_ROADS.
    return mndot.Incident(name, 0, reported, "", lane_code, "I-94", "EB", "", 45.0 + north_m / 111320.0, -93.295,
                          lanes, True)


# An eastbound motorway along 45 N from -93.31 to -93.29, feature 10, two segments.
INCIDENT_ROADS = incident_roads.parse(incident_roads.build([matcher.Road(
    10, True, "motorway", False, "I 94", [(45.0, -93.31), (45.0, -93.30), (45.0, -93.29)])]))


class IncidentFilesTest(unittest.TestCase):
    def files(self, read, roads=None, keys=((261110, "R"), (261110, "Empty")), now=T_INC, held=None):
        roads = {(261110, "R"): INCIDENT_ROADS} if roads is None else roads
        return incident_files.publish(read, lambda ks, t: ({k: roads[k] for k in ks if k in roads}, None), list(keys),
                                 now, held)

    def test_entries_and_dated_files_per_region(self):
        # Placed; a point 300 m from the road; nowhere, 3 km from every road.
        feed = [feed_incident("a"), feed_incident("b", lanes=(2, 0), north_m=300), feed_incident("c", north_m=3000)]
        got = self.files(lambda: (T_INC - 30, feed))
        self.assertEqual((got.count, got.error, got.placed, got.closing), (2, None, 1, 1))
        entries, data = got.files[(261110, "R")]
        self.assertEqual([e.segment for e in entries], [(10, 1, 0), None])
        made, decoded = inf.decode(data)
        self.assertEqual((made, [(e.segment, e.closes) for e in decoded]), (traffic_runs.file_timestamp(T_INC),
                                                                            [((10, 1, 0), True), (None, False)]))
        self.assertEqual(got.files[(261110, "Empty")], ([], inf.encode([], traffic_runs.file_timestamp(T_INC))))

    def test_any_failure_gives_dated_files_without_incidents(self):
        empty = inf.encode([], traffic_runs.file_timestamp(T_INC))

        def raises(e):
            def read():
                raise e
            return read

        for read, roads_of, error in (
            (raises(OSError("down")), None, "OSError"),
            (raises(ValueError("not XML")), None, "ValueError"),
            (raises(KeyError("bug")), None, "KeyError"),
            (lambda: (T_INC - 901, [feed_incident()]), None, "StaleFeed"),
            (lambda: (T_INC + 121, [feed_incident()]), None, "StaleFeed"),
            (lambda: (T_INC, [feed_incident(reported=-5)]), None, "ValueError"),
            (lambda: (T_INC, [feed_incident()]), "raise", "RuntimeError"),
        ):
            with self.subTest(error), self.assertLogs(incident_files.log, "WARNING"):
                if roads_of == "raise":
                    def broken(keys, now):
                        raise RuntimeError("bug")
                    got = incident_files.publish(read, broken, [(261110, "R")], T_INC)
                else:
                    got = self.files(read)
                self.assertEqual((got.count, got.error, got.placed, got.closing), (None, error, 0, 0))
                self.assertEqual(set(got.files), {(261110, "R")} | ({(261110, "Empty")} if roads_of is None else set()))
                for entries, data in got.files.values():
                    self.assertEqual((entries, data), ([], empty))

    def test_a_problem_with_the_roads_is_told(self):
        got = incident_files.publish(lambda: (T_INC, [feed_incident()]),
                                lambda ks, t: ({(261110, "R"): INCIDENT_ROADS}, "MissingIncidentRoads"),
                                [(261110, "R"), (261110, "Other")], T_INC)
        self.assertEqual((got.count, got.placed, got.error), (1, 1, "MissingIncidentRoads"))

    def test_a_failure_anywhere_is_caught_and_logged_by_its_type_only(self):
        for target in ("for_regions", "check_feed_time"):
            with self.subTest(target), mock.patch.object(incidents, target,
                                                         side_effect=KeyError("text of the feed")):
                with self.assertLogs("traffic_server", "WARNING") as logged:
                    got = self.files(lambda: (T_INC, [feed_incident()]))
                self.assertEqual((got.count, got.error), (None, "KeyError"))
                self.assertNotIn("text of the feed", "\n".join(logged.output))
                self.assertEqual(got.files[(261110, "R")], ([], inf.encode([], traffic_runs.file_timestamp(T_INC))))

    def test_a_missed_read_is_held_over_while_the_feed_is_300_s_old_at_most(self):
        feed = [feed_incident("a"), feed_incident("b", north_m=300)]
        good = self.files(lambda: (T_INC - 30, feed))
        self.assertEqual(good.feed, (T_INC - 30, feed))
        held = good.feed

        def down():
            raise OSError("down")

        def not_xml():
            raise ValueError("not XML")

        for read, now, error in ((down, T_INC + 60, "OSError"), (not_xml, T_INC + 120, "ValueError"),
                                 (down, T_INC - 30 + 300, "OSError")):
            with self.subTest(now), self.assertLogs(incident_files.log, "WARNING"):
                got = self.files(read, held=held, now=now)
                self.assertEqual((got.count, got.error, got.placed, got.closing, got.held_s),
                                 (2, error, 1, 1, now - (T_INC - 30)))
                self.assertEqual(got.feed, held)
                for key in good.files:
                    self.assertEqual(got.files[key][0], good.files[key][0])
                    made, entries = inf.decode(got.files[key][1])
                    self.assertEqual((made, entries),
                                     (traffic_runs.file_timestamp(now), inf.decode(good.files[key][1])[1]))
        empty = ([], inf.encode([], traffic_runs.file_timestamp(T_INC - 30 + 301)))
        with self.assertLogs(incident_files.log, "WARNING"):
            got = self.files(down, held=held, now=T_INC - 30 + 301)
        self.assertEqual((got.count, got.error, got.held_s, got.files[(261110, "R")]), (None, "OSError", None, empty))
        self.assertEqual(got.feed, held)  # too old to use, still the last one read
        # A problem with the roads as well: both are told.
        with self.assertLogs(incident_files.log, "WARNING"):
            got = incident_files.publish(
                down, lambda ks, t: ({(261110, "R"): INCIDENT_ROADS}, "MissingIncidentRoads"),
                [(261110, "R"), (261110, "Other")], T_INC, held)
        self.assertEqual((got.count, got.error, got.held_s), (2, "OSError; MissingIncidentRoads", 30))
        # Without a feed read before, as in a new instance: nothing.
        with self.assertLogs(incident_files.log, "WARNING"):
            got = self.files(down)
        self.assertEqual((got.count, got.error, got.held_s, got.feed), (None, "OSError", None, None))
        # A feed that is read but too old fails, is not made up for, and is not held.
        with self.assertLogs(incident_files.log, "WARNING"):
            got = self.files(lambda: (T_INC - 901, feed), held=held)
        self.assertEqual((got.count, got.error, got.held_s, got.feed), (None, "StaleFeed", None, held))
        # Nor a failure after the read, which is held all the same.
        with mock.patch.object(incidents, "for_regions", side_effect=KeyError("bug")), \
                self.assertLogs(incident_files.log, "WARNING"):
            got = self.files(lambda: (T_INC + 10, feed), held=held)
        self.assertEqual((got.count, got.error, got.held_s, got.feed), (None, "KeyError", None, (T_INC + 10, feed)))
        with mock.patch.object(incidents, "for_regions", side_effect=KeyError("bug")), \
                self.assertLogs(incident_files.log, "WARNING"):
            got = self.files(down, held=held)
        self.assertEqual((got.count, got.error, got.held_s), (None, "KeyError", None))

    def test_an_incident_in_several_map_versions_is_counted_once(self):
        # Rule 6 gives an incident one region per map version: with two versions it is in the files of both.
        keys = [(261110, "R"), (261111, "R")]
        got = self.files(lambda: (T_INC, [feed_incident("a")]), roads={key: INCIDENT_ROADS for key in keys}, keys=keys)
        self.assertEqual([len(got.files[key][0]) for key in keys], [1, 1])
        self.assertEqual((got.count, got.placed, got.closing), (1, 1, 2))

    def test_a_feed_with_more_than_1000_incidents_publishes_1000(self):
        feed = [feed_incident(f"n{i:05d}", reported=T_INC - i) for i in range(1200)]
        with self.assertLogs("traffic_server", "WARNING"):
            got = self.files(lambda: (T_INC, feed))
        entries, data = got.files[(261110, "R")]
        self.assertEqual((got.error, len(entries), len(inf.decode(data)[1])), (None, 1000, 1000))


class WriteFilesIncidentsTest(unittest.TestCase):
    def test_incidents_files_beside_the_traffic_files_and_closures_in_them(self):
        regions = {(261110, "R"): {"S1": matcher.Station(60.0, [(10, 0, 2, False)])}}
        got = incident_files.publish(lambda: (T_INC, [feed_incident()]),
                                lambda ks, t: ({(261110, "R"): INCIDENT_ROADS}, None), list(regions), T_INC)
        with tempfile.TemporaryDirectory() as out:
            self.assertEqual(publisher.write_files(regions, {"S1": 20.0}, out, T_INC, None, got.files), (1, 0))
            with open(os.path.join(out, "261110", "R.traffic"), "rb") as f:
                self.assertEqual(tf.decode(f.read()), [tf.Run(10, 0, 1, False, tf.G3),
                                                       tf.Run(10, 1, 1, False, tf.TEMP_BLOCK)])
            with open(os.path.join(out, "261110", "R.incidents"), "rb") as f:
                self.assertEqual(f.read(), got.files[(261110, "R")][1])
            self.assertEqual(sorted(os.listdir(os.path.join(out, "261110"))), ["R.incidents", "R.traffic"])

    def test_closures_that_fail_leave_the_traffic_as_without(self):
        regions = {(261110, "R"): {"S1": matcher.Station(60.0, [(10, 0, 2, False)])}}
        got = incident_files.publish(lambda: (T_INC, [feed_incident()]),
                                lambda ks, t: ({(261110, "R"): INCIDENT_ROADS}, None), list(regions), T_INC)
        with tempfile.TemporaryDirectory() as without, tempfile.TemporaryDirectory() as out:
            publisher.write_files(regions, {"S1": 20.0}, without, T_INC)
            with mock.patch.object(traffic_runs, "with_closures", side_effect=RuntimeError("bug")), \
                    self.assertLogs(traffic_runs.log, "WARNING") as logged:
                self.assertEqual(publisher.write_files(regions, {"S1": 20.0}, out, T_INC, None, got.files), (1, 0))
            self.assertIn("RuntimeError", logged.output[0])
            with open(os.path.join(without, "261110", "R.traffic"), "rb") as a, \
                    open(os.path.join(out, "261110", "R.traffic"), "rb") as b:
                self.assertEqual(a.read(), b.read())

    def test_an_incidents_file_that_cannot_be_written_is_not_a_failure(self):
        regions = {(261110, "R"): {}}
        files = {(261110, "R"): ([], inf.encode([], 0))}
        with tempfile.TemporaryDirectory() as out:
            os.makedirs(os.path.join(out, "261110", "R.incidents", "in the way"))
            with self.assertLogs(publisher.log, "WARNING"):
                self.assertEqual(publisher.write_files(regions, {}, out, T_INC, None, files), (1, 0))
            self.assertTrue(os.path.exists(os.path.join(out, "261110", "R.traffic")))


class PublisherTest(unittest.TestCase):
    def test_the_estimated_stations_are_logged_as_stations_of_all_regions(self):
        regions = {(261110, "R"): chain(("A", 60.0, 0), ("D", 60.0, 500), ("B", 60.0, 1000)),
                   (261110, "Q"): chain(("A", 60.0, 0), ("D1", 60.0, 500), ("D2", 60.0, 900), ("B", 60.0, 1000))}
        with tempfile.TemporaryDirectory() as out:
            with self.assertLogs(publisher.log, "INFO") as logs:
                self.assertEqual(publisher.write_files(regions, {"A": 30.0, "B": 30.0}, out, T_INC), (2, 0))
            self.assertEqual(logs.output, ["INFO:traffic_server.publisher:3 stations without a speed estimated"])
            with open(os.path.join(out, "261110", "R.traffic"), "rb") as f:
                self.assertEqual(tf.decode(f.read()), [tf.Run(10, 0, 30, False, tf.G3)])
            # Nothing is said when there is nothing to say.
            with self.assertNoLogs(publisher.log, "INFO"):
                publisher.write_files(regions, {"A": 30.0, "D": 30.0, "D1": 30.0, "D2": 30.0, "B": 30.0}, out, T_INC)

    def test_runs(self):
        runs = traffic_runs.build_runs(MATCHING, {"S1": 20.0, "S3": 50.0, "S9": 1.0})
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
            publisher.write_files(regions, {"S2": 59.0}, out)[0]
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
            self.assertEqual(publisher.write_files(regions, {"S2": 59.0}, out)[0], 1)
            path = os.path.join(out, "261110", "R.traffic")
            os.utime(path, (1, 1))
            self.assertEqual(publisher.write_files(regions, {"S2": 58.0}, out)[0], 0)
            self.assertEqual(os.stat(path).st_mtime, 1)
            self.assertEqual(publisher.write_files(regions, {"S2": 20.0}, out)[0], 1)

    def test_file_says_when_it_was_made(self):
        # In steps of REFRESH_S, so that traffic that does not change is the same file for a while.
        self.assertEqual(traffic_runs.REFRESH_S, 300)
        self.assertEqual(traffic_runs.file_timestamp(1795806270.9), 1795806000)
        self.assertEqual(traffic_runs.file_timestamp(1795806300), 1795806300)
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
                self.assertEqual(publisher.write_files(regions, {"S1": 20.0}, out)[0], 2)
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

    def incident_publisher(self, read_incidents):
        return publisher.Publisher(
            self.regions, self.out, self.read, window_s=90, max_age_s=300, clock=lambda: self.wall,
            monotonic=lambda: self.mono, read_incidents=read_incidents,
            incident_roads=lambda keys, now: ({(261110, "R"): INCIDENT_ROADS}, None),
        )

    def incidents_file(self, region="R"):
        with open(os.path.join(self.out, "261110", region + ".incidents"), "rb") as f:
            return inf.decode(f.read())

    def test_incidents_feed_down_leaves_the_traffic_alone(self):
        self.cycle((self.T0, {"S1": 20.0, "S2": 59.0}))
        with open(os.path.join(self.out, "261110", "R.traffic"), "rb") as f:
            without = f.read()
        self.assertFalse(os.path.exists(os.path.join(self.out, "261110", "R.incidents")))

        def down():
            raise OSError("incidents down")

        for read_incidents in (down, lambda: (self.T0 - 3600, [feed_incident(reported=self.T0 - 4000)])):
            with self.subTest(read_incidents):
                tmp = tempfile.TemporaryDirectory()
                self.addCleanup(tmp.cleanup)
                self.out = tmp.name
                self.feed = []
                self.pub = self.incident_publisher(read_incidents)
                self.wall -= 30
                self.mono -= 30
                self.cycle((self.T0, {"S1": 20.0, "S2": 59.0}))
                with open(os.path.join(self.out, "261110", "R.traffic"), "rb") as f:
                    self.assertEqual(f.read(), without)
                for region in ("R", "Empty"):
                    self.assertEqual(self.incidents_file(region), (traffic_runs.file_timestamp(self.wall), []))
                self.assertTrue(os.path.exists(os.path.join(self.out, ".heartbeat")))

    def test_a_missed_read_of_the_incidents_is_held_over_for_5_minutes(self):
        down = []

        def read():
            if down:
                raise OSError("down")
            return int(self.wall), [feed_incident()]

        self.pub = self.incident_publisher(read)
        self.cycle((self.T0, {"S1": 20.0}))
        feed_time = int(self.wall)
        before = self.incidents_file()[1]
        self.assertEqual([e.closes for e in before], [True])
        down.append(True)
        self.cycle((self.T0 + 30, {"S1": 20.0}))
        self.assertEqual(self.incidents_file(), (traffic_runs.file_timestamp(self.wall), before))
        self.assertIn(tf.TEMP_BLOCK, self.published())
        # Down for 6 minutes: nothing.
        while self.wall - feed_time <= incident_files.HOLD_S:
            self.cycle((self.T0, {"S1": 20.0}))
        self.assertEqual(self.incidents_file()[1], [])
        self.assertNotIn(tf.TEMP_BLOCK, self.published())
        # A new publisher has nothing to hold.
        self.pub = self.incident_publisher(read)
        self.cycle((self.T0, {"S1": 20.0}))
        self.assertEqual(self.incidents_file()[1], [])

    def test_incidents_every_cycle_and_none_at_the_end(self):
        incidents = [feed_incident()]
        self.pub = self.incident_publisher(lambda: (int(self.wall), list(incidents)))
        self.cycle((self.T0, {"S1": 20.0}))
        self.assertEqual([e.segment for e in self.incidents_file()[1]], [(10, 1, 0)])
        self.assertEqual(self.incidents_file("Empty")[1], [])
        with open(os.path.join(self.out, "261110", "R.traffic"), "rb") as f:
            self.assertIn(tf.Run(10, 1, 1, False, tf.TEMP_BLOCK), tf.decode(f.read()))
        # Gone from the feed, gone from the file and the closure with it.
        incidents = []
        self.cycle(None)
        self.assertEqual(self.incidents_file()[1], [])
        self.assertNotIn(tf.TEMP_BLOCK, self.published())
        incidents = [feed_incident()]
        self.cycle(None)
        with self.assertLogs("traffic_server", "INFO"):
            self.pub.clear()
        self.assertEqual(self.incidents_file()[1], [])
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
