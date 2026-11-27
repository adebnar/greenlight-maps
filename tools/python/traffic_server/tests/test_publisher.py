import os
import tempfile
import unittest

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

    def test_old_feed_is_no_traffic(self):
        s = publisher.Smoother(window_s=90)
        s.add(1000, {"S1": 20.0})
        self.assertEqual(publisher.current_speeds(s, now=1060, max_age_s=300), {"S1": 20.0})
        # The feed stopped: after five minutes there is no traffic instead of the last known one.
        self.assertEqual(publisher.current_speeds(s, now=1301, max_age_s=300), {})


if __name__ == "__main__":
    unittest.main()
