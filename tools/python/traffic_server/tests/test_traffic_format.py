import unittest
import zlib

from traffic_server import traffic_format as tf


class TrafficFormatTest(unittest.TestCase):
    def test_one_run_matches_the_bytes_the_app_reads(self):
        # The same bytes are in TrafficInfo_MalformedRunsThrow of libs/traffic/traffic_tests.
        data = tf.encode([tf.Run(fid=5, first=2, count=3, reverse=True, group=tf.G1)])
        self.assertEqual(zlib.decompress(data), bytes([3, 0, 1, 5, 2, 2, 0x11]))

    def test_no_traffic(self):
        self.assertEqual(zlib.decompress(tf.encode([])), bytes([3, 0, 0]))
        self.assertEqual(tf.decode(tf.encode([])), [])

    def test_timestamp(self):
        runs = [tf.Run(fid=5, first=2, count=3, reverse=True, group=tf.G1)]
        # 300 is 0xAC 0x02 as a varuint.
        self.assertEqual(zlib.decompress(tf.encode(runs, 300)), bytes([3, 0xAC, 0x02, 1, 5, 2, 2, 0x11]))
        for timestamp in (0, 1, 1795825650, 1 << 40):
            data = tf.encode(runs, timestamp)
            self.assertEqual(tf.timestamp(data), timestamp)
            self.assertEqual(tf.decode(data), runs)
        self.assertEqual(tf.timestamp(tf.encode(runs)), 0)
        for bad in (-1, 1.5, 1 << 64):
            with self.assertRaises(ValueError):
                tf.encode(runs, bad)

    def test_round_trip_is_sorted_by_feature(self):
        runs = [
            tf.Run(fid=4294967295, first=7, count=1, reverse=False, group=tf.TEMP_BLOCK),
            tf.Run(fid=777777, first=100, count=1000, reverse=True, group=tf.G1),
            tf.Run(fid=5, first=32767, count=1, reverse=True, group=tf.G4, crowd=True),
            tf.Run(fid=5, first=0, count=2, reverse=False, group=tf.G5),
        ]
        decoded = tf.decode(tf.encode(runs))
        self.assertEqual([r.fid for r in decoded], [5, 5, 777777, 4294967295])
        self.assertEqual(sorted(decoded), sorted(runs))

    def test_rejects_what_the_app_would_reject(self):
        for bad in (
            tf.Run(fid=1, first=32767, count=2, reverse=False, group=tf.G1),
            tf.Run(fid=1, first=0, count=0, reverse=False, group=tf.G1),
            tf.Run(fid=1 << 32, first=0, count=1, reverse=False, group=tf.G1),
            tf.Run(fid=1, first=0, count=1, reverse=False, group=8),
            tf.Run(fid=-1, first=0, count=1, reverse=False, group=tf.G1),
        ):
            with self.assertRaises(ValueError):
                tf.encode([bad])

    def test_rejects_more_segments_than_the_app_accepts(self):
        # TrafficInfo::kMaxSegmentsCount of libs/traffic/traffic_info.hpp.
        self.assertEqual(tf.MAX_SEGMENTS, 1 << 18)
        runs = [tf.Run(fid=i, first=0, count=32768, reverse=False, group=tf.G1) for i in range(8)]
        self.assertEqual(len(tf.decode(tf.encode(runs))), 8)
        with self.assertRaises(ValueError):
            tf.encode(runs + [tf.Run(fid=8, first=0, count=1, reverse=False, group=tf.G1)])


if __name__ == "__main__":
    unittest.main()
