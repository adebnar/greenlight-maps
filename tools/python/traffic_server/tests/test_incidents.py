import gzip
import json
import math
import time
import tracemalloc
import unittest

from traffic_server import incident_roads, incidents, matcher, mndot
from traffic_server import incidents_format as inf

LAT0, LON0 = 45.0, -93.3
_KX = 111320.0 * math.cos(math.radians(LAT0))


def at(east_m: float, north_m: float):
    """A point this many metres east and north of (LAT0, LON0)."""
    return LAT0 + north_m / 111320.0, LON0 + east_m / _KX


def road(fid, points_m, oneway=True, cls="motorway", link=False, ref="I 94"):
    return matcher.Road(fid, oneway, cls, link, ref, [at(e, n) for e, n in points_m])


def roads_of(*rs) -> incident_roads.Roads:
    return incident_roads.parse(incident_roads.build(list(rs)))


def incident(east_m=0.0, north_m=0.0, heading="WB", name="i1", lane_code="Mainline", lanes=(0, 0), reported=1000,
             kind=0):
    lat, lon = at(east_m, north_m)
    return mndot.Incident(name, kind, reported, "Debris", lane_code, "I-94", heading, "Dale St", lat, lon, lanes, True)


# A divided road running east-west: the westbound carriageway 20 m north of the eastbound one, both one-way.
WESTBOUND = road(1, [(500, 20), (0, 20), (-500, 20)])
EASTBOUND = road(2, [(-500, 0), (0, 0), (500, 0)])


class IncidentRoadsTest(unittest.TestCase):
    def test_motorway_and_trunk_roads_with_links_and_nothing_else(self):
        rs = roads_of(
            road(5, [(0, 0), (10, 0)]),
            road(3, [(0, 0), (10, 0)], cls="trunk", link=True, ref=""),
            road(4, [(0, 0), (10, 0)], cls="primary"),
            road(6, [(0, 0)]),
        )
        self.assertEqual(rs.fids, [3, 5])
        self.assertEqual((rs.link, rs.oneway, rs.refs), ([True, False], [True, True], ["", "I 94"]))

    def test_coordinates_in_1e5_degrees(self):
        data = incident_roads.build([matcher.Road(7, False, "trunk", False, "US 10", [(45.123456, -93.000004),
                                                                                       (45.2, -93.1)])])
        doc = json.loads(gzip.decompress(data))
        self.assertEqual(doc, {"version": 1, "roads": [[7, 0, 0, "US 10", [4512346, -9300000, 4520000, -9310000]]]})

    def test_same_roads_give_the_same_bytes(self):
        a = incident_roads.build([EASTBOUND, WESTBOUND, EASTBOUND])
        b = incident_roads.build([WESTBOUND, EASTBOUND])
        self.assertEqual(a, b)
        self.assertEqual(roads_of(EASTBOUND, WESTBOUND).fids, [1, 2])

    def test_box(self):
        rs = roads_of(EASTBOUND, WESTBOUND)
        self.assertTrue(rs.contains(*at(0, 10)))
        self.assertFalse(rs.contains(*at(0, 30)))
        self.assertFalse(rs.contains(*at(600, 10)))
        self.assertIsNone(roads_of().box)
        self.assertFalse(roads_of().contains(LAT0, LON0))

    def test_parse_refuses_what_build_did_not_write(self):
        def gz(doc) -> bytes:
            return gzip.compress(json.dumps(doc).encode())

        good = [1, 1, 0, "", [4500000, -9330000, 4500100, -9330000]]
        incident_roads.parse(gz({"version": 1, "roads": [good]}))
        for bad in (
            b"not gzip",
            gzip.compress(b"not json"),
            gz([]),
            gz({"version": 2, "roads": []}),
            gz({"version": 1}),
            gz({"version": 1, "roads": [good, good]}),
            gz({"version": 1, "roads": [[1, 1, 0, "", [4500000, -9330000]]]}),
            gz({"version": 1, "roads": [[1, 1, 0, "", [4500000, -9330000, 4500100]]]}),
            gz({"version": 1, "roads": [[1, 2, 0, "", good[4]]]}),
            gz({"version": 1, "roads": [[-1, 1, 0, "", good[4]]]}),
            gz({"version": 1, "roads": [[1, 1, 0, 5, good[4]]]}),
            gz({"version": 1, "roads": [[1, 1, 0, "", [9100000, 0, 0, 0]]]}),
            gz({"version": 1, "roads": [[1, 1, 0, "", [0, 0, 0.5, 0]]]}),
            gzip.compress(b" " * (incident_roads.MAX_INFLATED + 1)),
        ):
            with self.subTest(bad[:40]), self.assertRaises(ValueError):
                incident_roads.parse(bad)


class CacheTest(unittest.TestCase):
    def setUp(self):
        self.objects = {(1, "A"): incident_roads.build([EASTBOUND])}
        self.reads = []
        self.fail = False

        def read(key):
            self.reads.append(key)
            if self.fail:
                raise OSError("HTTP 503")
            return self.objects.get(key)

        self.cache = incident_roads.Cache(read, 600)

    def test_read_once_per_interval_and_parsed_once_per_content(self):
        first = self.cache.get([(1, "A"), (1, "B")], 0)
        self.assertEqual(list(first), [(1, "A")])
        self.assertIs(self.cache.get([(1, "A"), (1, "B")], 599)[(1, "A")], first[(1, "A")])
        self.assertEqual(len(self.reads), 2)
        # Read again after the interval, the same bytes are not parsed again.
        self.assertIs(self.cache.get([(1, "A")], 600)[(1, "A")], first[(1, "A")])
        self.assertEqual(len(self.reads), 3)
        self.objects[(1, "A")] = incident_roads.build([WESTBOUND])
        self.assertEqual(self.cache.get([(1, "A")], 1200)[(1, "A")].fids, [1])

    def test_failure_keeps_the_roads_and_is_tried_again_at_the_next_call(self):
        kept = self.cache.get([(1, "A")], 0)[(1, "A")]
        self.fail = True
        self.assertIs(self.cache.get([(1, "A")], 700)[(1, "A")], kept)
        self.fail = False
        self.objects[(1, "A")] = b"broken"
        self.assertIs(self.cache.get([(1, "A")], 701)[(1, "A")], kept)
        self.objects[(1, "A")] = incident_roads.build([WESTBOUND])
        self.assertEqual(self.cache.get([(1, "A")], 702)[(1, "A")].fids, [1])
        self.assertEqual(len(self.reads), 4)

    def test_gone_object_and_region_drop_the_roads(self):
        self.cache.get([(1, "A")], 0)
        del self.objects[(1, "A")]
        self.assertEqual(self.cache.get([(1, "A")], 600), {})
        self.objects[(1, "A")] = incident_roads.build([EASTBOUND])
        self.cache.get([(1, "A")], 1200)
        self.assertEqual(self.cache.get([], 1300), {})


class PlaceTest(unittest.TestCase):
    def test_the_carriageway_of_the_heading(self):
        rs = roads_of(WESTBOUND, EASTBOUND)
        # 8 m from the eastbound carriageway, 12 m from the westbound one.
        self.assertEqual(incidents.place(incident(100, 8, "WB"), rs), (1, 0, 0))
        self.assertEqual(incidents.place(incident(-100, 8, "EB"), rs), (2, 0, 0))
        self.assertEqual(incidents.place(incident(100, 8, "EB"), rs), (2, 1, 0))
        self.assertIsNone(incidents.place(incident(100, 8, "NB"), rs))
        self.assertIsNone(incidents.place(incident(100, 8, "SB"), rs))
        self.assertIsNone(incidents.place(incident(100, 8, ""), rs))

    def test_a_two_way_road_gives_the_direction_that_agrees(self):
        rs = roads_of(road(3, [(0, -500), (0, 0), (0, 500)], oneway=False))
        self.assertEqual(incidents.place(incident(5, 100, "NB"), rs), (3, 1, 0))
        self.assertEqual(incidents.place(incident(5, 100, "SB"), rs), (3, 1, 1))
        self.assertEqual(incidents.place(incident(5, -100, "SB"), rs), (3, 0, 1))
        # One way: only along its points.
        rs = roads_of(road(3, [(0, -500), (0, 0), (0, 500)], oneway=True))
        self.assertIsNone(incidents.place(incident(5, 100, "SB"), rs))

    def test_within_40_m(self):
        rs = roads_of(EASTBOUND)
        self.assertEqual(incidents.place(incident(0, 39, "EB"), rs), (2, 0, 0))
        self.assertIsNone(incidents.place(incident(0, 41, "EB"), rs))
        self.assertIsNone(incidents.place(incident(541, 0, "EB"), rs))
        self.assertEqual(incidents.place(incident(530, 0, "EB"), rs), (2, 1, 0))

    def test_heading_within_60_degrees(self):
        # Bearing 50 degrees (north-east), then 80.
        rs = roads_of(road(4, [(0, 0), (math.sin(math.radians(50)) * 300, math.cos(math.radians(50)) * 300)]))
        self.assertEqual(incidents.place(incident(110, 100, "NB"), rs), (4, 0, 0))
        self.assertEqual(incidents.place(incident(110, 100, "EB"), rs), (4, 0, 0))
        rs = roads_of(road(4, [(0, 0), (math.sin(math.radians(80)) * 300, math.cos(math.radians(80)) * 300)]))
        self.assertIsNone(incidents.place(incident(100, 20, "NB"), rs))
        self.assertEqual(incidents.place(incident(100, 20, "EB"), rs), (4, 0, 0))

    def test_a_frontage_road_6_m_away_is_a_tie(self):
        # Eastbound, 6 m south of the eastbound carriageway: the incident 2 m south of it is 4 m from the frontage.
        frontage = road(9, [(-500, -6), (500, -6)], cls="trunk", ref="")
        rs = roads_of(EASTBOUND, frontage)
        self.assertIsNone(incidents.place(incident(0, -2, "EB"), rs))
        # Roads further apart are told apart: 10 m and 16 m.
        far = road(9, [(-500, -26), (500, -26)], cls="trunk", ref="")
        self.assertEqual(incidents.place(incident(0, -10, "EB"), roads_of(EASTBOUND, far)), (2, 0, 0))
        # The other direction does not compete.
        self.assertEqual(incidents.place(incident(0, 8, "WB"), roads_of(WESTBOUND, EASTBOUND, frontage)), (1, 0, 0))

    def test_the_next_feature_of_the_same_road_is_no_tie(self):
        # The carriageway in two features that meet at x = 0; the incident 10 m past the end of the first.
        rs = roads_of(road(1, [(-500, 0), (0, 0)]), road(2, [(0, 0), (500, 0)]))
        self.assertEqual(incidents.place(incident(10, 20, "EB"), rs), (2, 0, 0))
        self.assertEqual(incidents.place(incident(-10, 20, "EB"), rs), (1, 0, 0))
        self.assertIn(incidents.place(incident(0, 20, "EB"), rs), ((1, 0, 0), (2, 0, 0)))
        # A ramp that leaves the main road: near where it leaves, the main road.
        rs = roads_of(EASTBOUND, road(3, [(0, 0), (200, -60)], link=True))
        self.assertEqual(incidents.place(incident(-3, 2, "EB"), rs), (2, 0, 0))
        # Where it has left, a tie.
        self.assertIsNone(incidents.place(incident(5, 1, "EB"), rs))

    def test_ties_are_independent_of_the_order(self):
        frontage = road(9, [(-500, -6), (500, -6)], cls="trunk", ref="")
        for rs in (roads_of(EASTBOUND, frontage), roads_of(frontage, EASTBOUND)):
            self.assertIsNone(incidents.place(incident(0, -3, "EB"), rs))

    def test_placement_is_quick(self):
        rs = roads_of(*[road(i, [(x, i * 100) for x in range(-5000, 5001, 50)]) for i in range(200)])
        started = time.monotonic()
        for k in range(500):
            incidents.place(incident(k * 10 - 2500, 50 * (k % 40), "EB"), rs)
        self.assertLess(time.monotonic() - started, 2.0)


class ClosesTest(unittest.TestCase):
    def test_only_the_main_line_with_every_travel_lane_blocked_and_placed(self):
        placed = (1, 0, 0)
        self.assertTrue(incidents.closes(incident(lanes=(2, 2, 2)), placed))
        self.assertTrue(incidents.closes(incident(lanes=(2,)), placed))
        self.assertFalse(incidents.closes(incident(lanes=(2, 2, 2)), None))
        self.assertFalse(incidents.closes(incident(lanes=(2, 1, 2)), placed))
        self.assertFalse(incidents.closes(incident(lanes=()), placed))
        self.assertFalse(incidents.closes(incident(lanes=(2, 2), lane_code="Exit"), placed))
        self.assertFalse(incidents.closes(incident(lanes=(2, 2), lane_code="mainline"), placed))

    def test_all_lanes_blocked_on_a_ramp_does_not_close(self):
        rs = roads_of(road(3, [(-200, 0), (200, 0)], link=True, cls="motorway"))
        inc = incident(0, 2, "EB", lane_code="Merge", lanes=(2,))
        placed = incidents.place(inc, rs)
        self.assertEqual(placed, (3, 0, 0))
        self.assertFalse(incidents.closes(inc, placed))
        [e] = incidents.entries([inc], rs, [])
        self.assertFalse(e.closes)


class EntriesTest(unittest.TestCase):
    def test_entry_fields(self):
        rs = roads_of(WESTBOUND, EASTBOUND)
        inc = incident(100, 8, "WB", lanes=(2, 2), reported=1234, kind=inf.INCIDENT_STALL)
        [e] = incidents.entries([inc], rs, [])
        self.assertEqual(e, inf.Entry(inf.INCIDENT_STALL, inc.lat, inc.lon, (1, 0, 0), True, 1234, (2, 2), "Debris",
                                      "I-94", "WB", "Dale St"))

    def test_an_incident_belongs_to_the_region_that_places_it(self):
        a = roads_of(EASTBOUND)
        # The same box, other roads: they do not place it.
        b = roads_of(road(8, [(500, 60), (-500, -40)], cls="trunk"))
        inc = incident(0, 2, "EB")
        self.assertEqual(incidents.place(inc, a), (2, 0, 0))
        self.assertTrue(b.contains(inc.lat, inc.lon))
        self.assertIsNone(incidents.place(inc, b))
        self.assertEqual([e.segment for e in incidents.entries([inc], a, [b])], [(2, 0, 0)])
        self.assertEqual(incidents.entries([inc], b, [a]), [])

    def test_an_incident_nobody_places_is_a_point_in_every_box_that_contains_it(self):
        a, b = roads_of(road(2, [(-500, -30), (500, 30)])), roads_of(road(1, [(500, 30), (-500, -30)]))
        inc = incident(0, 10, "NB")
        self.assertEqual([e.segment for e in incidents.entries([inc], a, [b])], [None])
        self.assertEqual([e.segment for e in incidents.entries([inc], b, [a])], [None])
        outside = incident(0, 300, "NB")
        self.assertEqual(incidents.entries([outside], a, [b]), [])
        self.assertEqual(incidents.entries([inc], roads_of(), [a]), [])

    def test_sorted_by_name(self):
        rs = roads_of(EASTBOUND)
        feed = [incident(0, 1, "EB", name="b"), incident(0, 1, "EB", name="a"), incident(0, 1, "EB", name="c")]
        self.assertEqual([e.reported for e in incidents.entries(feed, rs, [])], [1000] * 3)
        names = [incidents.entries([f], rs, [])[0] for f in feed]
        self.assertEqual(incidents.entries(feed, rs, []), [names[1], names[0], names[2]])


class ForRegionsTest(unittest.TestCase):
    def test_every_region_of_a_map_version(self):
        a, b = roads_of(EASTBOUND), roads_of(road(5, [(0, 5000), (500, 5000)]))
        feed = [incident(0, 1, "EB", name="x"), incident(100, 5001, "EB", name="y")]
        got = incidents.for_regions(feed, {(1, "A"): a, (1, "B"): b, (2, "A"): a}, [(1, "A"), (1, "B"), (2, "A"),
                                                                                    (2, "C")])
        self.assertEqual({k: [e.segment for e in v] for k, v in got.items()},
                         {(1, "A"): [(2, 0, 0)], (1, "B"): [(5, 0, 0)], (2, "A"): [(2, 0, 0)], (2, "C"): []})

    def test_more_than_1000_keeps_the_most_recent(self):
        rs = roads_of(EASTBOUND)
        feed = [incident(0, 1, "EB", name=f"n{i:05d}", reported=10_000 - i) for i in range(1005)]
        with self.assertLogs(incidents.log, "WARNING") as logged:
            got = incidents.for_regions(feed, {(1, "A"): rs}, [(1, "A")])[(1, "A")]
        self.assertIn("1005", logged.output[0])
        self.assertEqual(len(got), inf.MAX_ENTRIES)
        self.assertEqual(min(e.reported for e in got), 10_000 - 999)
        self.assertEqual(got, sorted(got, key=lambda e: e.reported, reverse=True))  # sorted by name, n00000 first
        inf.encode(got)


class FeedAgeTest(unittest.TestCase):
    def test_old_or_future_feed_fails(self):
        incidents.check_feed_time(1000, 1000 + 900)
        incidents.check_feed_time(1000 + 120, 1000)
        with self.assertRaises(incidents.StaleFeed):
            incidents.check_feed_time(1000, 1000 + 901)
        with self.assertRaises(incidents.StaleFeed):
            incidents.check_feed_time(1000 + 121, 1000)


class MemoryTest(unittest.TestCase):
    def test_parsed_minneapolis_sized_roads_are_small(self):
        # 11,500 roads of 8 points, as the motorways and trunk roads of Minneapolis (about 90,000 points).
        rs = [road(i, [((i % 100) * 300 + k * 30, (i // 100) * 300) for k in range(8)]) for i in range(11_500)]
        data = incident_roads.build(rs)
        tracemalloc.start()
        parsed = incident_roads.parse(data)
        size = tracemalloc.get_traced_memory()[0]
        tracemalloc.stop()
        self.assertEqual(len(parsed.fids), 11_500)
        self.assertLess(size, 16 << 20)


if __name__ == "__main__":
    unittest.main()
