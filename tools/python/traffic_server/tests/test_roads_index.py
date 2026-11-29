import json
import unittest

from traffic_server import matcher, roads_index

P = [(45.0, -93.30), (45.0, -93.29), (45.0, -93.28)]


def road(fid, cls="trunk", link=False, oneway=True, points=P):
    return matcher.Road(fid, oneway, cls, link, "", list(points))


FIXTURE = [
    road(9, "primary"),
    road(30, "motorway", oneway=True),
    road(10, "trunk", oneway=False),
    road(20, "motorway", link=True),
    road(40, "trunk", points=P[:1]),
    road(50, "secondary"),
]


class BuildTest(unittest.TestCase):
    def test_name(self):
        self.assertEqual(roads_index.INDEX_VERSION, 1)
        self.assertEqual(
            roads_index.name(1, "US_Minnesota_Minneapolis"), "roads/1/US_Minnesota_Minneapolis.reportable.json"
        )

    def test_motorways_and_trunk_roads_only_ordered_by_fid(self):
        built = json.loads(roads_index.build(FIXTURE))
        self.assertEqual(built, {"version": 1, "roads": [[10, 2, 0, 0], [30, 2, 1, 1]]})

    def test_empty(self):
        self.assertEqual(json.loads(roads_index.build([])), {"version": 1, "roads": []})

    def test_same_roads_same_bytes(self):
        self.assertEqual(roads_index.build(FIXTURE), roads_index.build(list(reversed(FIXTURE))))


class ParseTest(unittest.TestCase):
    def test_round_trip(self):
        index = roads_index.RoadIndex.parse(roads_index.build(FIXTURE))
        self.assertEqual(index.get(30), (2, True, True))
        self.assertEqual(index.get(10), (2, False, False))

    def test_unknown_fid(self):
        index = roads_index.RoadIndex.parse(roads_index.build(FIXTURE))
        for fid in (20, 40, 9, 0, -1):
            self.assertIsNone(index.get(fid))

    def test_not_this_format(self):
        for data in (
            b"not json",
            b"\xff\xfe",
            b"[]",
            b'{"version": 2, "roads": []}',
            b'{"version": true, "roads": []}',
            b'{"version": 1}',
            b'{"version": 1, "roads": {}}',
            b'{"version": 1, "roads": [[1, 2, 0]]}',
            b'{"version": 1, "roads": [[1, 2, 0, 0, 0]]}',
            b'{"version": 1, "roads": [5]}',
            b'{"version": 1, "roads": [[-1, 2, 0, 0]]}',
            b'{"version": 1, "roads": [[true, 2, 0, 0]]}',
            b'{"version": 1, "roads": [[1, 2, true, 0]]}',
            b'{"version": 1, "roads": [[1, 2, 2, 0]]}',
            b'{"version": 1, "roads": [[1, 0, 0, 0]]}',
            b'{"version": 1, "roads": [[1, 1.5, 0, 0]]}',
            b'{"version": 1, "roads": [[1, "2", 0, 0]]}',
            b'{"version": 1, "roads": [[1, 2, 0, 0], [1, 3, 0, 0]]}',
        ):
            with self.assertRaises(ValueError, msg=data):
                roads_index.RoadIndex.parse(data)


if __name__ == "__main__":
    unittest.main()
