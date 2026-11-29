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


class ManifestTest(unittest.TestCase):
    def test_build(self):
        self.assertEqual(roads_index.MANIFEST_NAME, "roads/manifest.json")
        built = roads_index.build_manifest([(261110, "B"), (261001, "Z"), (261110, "A C"), (261110, "B")])
        self.assertEqual(built, b'{"version":1,"regions":[[261001,"Z"],[261110,"A C"],[261110,"B"]]}')

    def test_pairs_of_a_listing(self):
        names = ["roads/261110/A.reportable.json", "roads/261110/B C.reportable.json", "roads/manifest.json",
                 "roads/x/A.reportable.json", "roads/261110/.reportable.json", "roads/261110/A.json",
                 "roads/261110/a/b.reportable.json", "match/261110/A.match.json"]
        self.assertEqual(roads_index.pairs_of(names), [(261110, "A"), (261110, "B C")])

    def test_round_trip(self):
        pairs = {(261110, "A"), (261201, "B")}
        self.assertEqual(roads_index.parse_manifest(roads_index.build_manifest(pairs), 10), pairs)
        self.assertEqual(roads_index.parse_manifest(roads_index.build_manifest([]), 10), frozenset())

    def test_too_many_entries(self):
        data = roads_index.build_manifest([(261110, f"R{i}") for i in range(11)])
        with self.assertRaises(ValueError):
            roads_index.parse_manifest(data, 10)
        self.assertEqual(len(roads_index.parse_manifest(data, 11)), 11)

    def test_not_a_manifest(self):
        for data in (
            b"not json",
            b"\xff",
            b"[]",
            b'{"version": 2, "regions": []}',
            b'{"version": 1}',
            b'{"version": 1, "regions": {}}',
            b'{"version": 1, "regions": [[261110]]}',
            b'{"version": 1, "regions": [["261110", "A"]]}',
            b'{"version": 1, "regions": [[true, "A"]]}',
            b'{"version": 1, "regions": [[261110, 5]]}',
            b'{"version": 1, "regions": [[261110, "A", 1]]}',
            b'{"version": 1, "regions": [[261110, "A"]], "x": 1}',
            b'{"version": 1, "regions": []}' + b" " * 2000,  # more bytes than 10 entries can have
        ):
            with self.assertRaises(ValueError, msg=data):
                roads_index.parse_manifest(data, 10)


if __name__ == "__main__":
    unittest.main()
