import gzip
import json
import math
import random
import tracemalloc
import unittest
from unittest import mock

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


def along(bearing, distance_m, left_m=0.0, x=0.0, y=0.0):
    """The point |distance_m| from (x, y) at |bearing|, |left_m| to the left of that line."""
    b = math.radians(bearing)
    return (x + math.sin(b) * distance_m - math.cos(b) * left_m, y + math.cos(b) * distance_m + math.sin(b) * left_m)


def at_bearing(bearing):
    """Feature 4, one way, 300 m from the origin at |bearing|."""
    return road(4, [(0, 0), along(bearing, 300)])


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

    def test_parse_refuses_long_segments_and_far_points_without_the_cost(self):
        def gz(coords) -> bytes:
            return gzip.compress(json.dumps({"version": 1, "roads": [[1, 1, 0, "", coords]]}).encode())

        # 74 bytes: one segment of 4 degrees, which a grid of its box would make ~10^8 cells of.
        long_one = gz([4500000, -9330000, 4900000, -9330000])
        self.assertLess(len(long_one), 100)
        far_one = gz([4500000, -9330000, 4500100, -9330000, 4500200, -9330000] * 3 + [0, 0, 0, 100])
        for bad in (long_one, far_one):
            tracemalloc.start()
            with self.assertRaises(ValueError):
                incident_roads.parse(bad)
            peak = tracemalloc.get_traced_memory()[1]
            tracemalloc.stop()
            self.assertLess(peak, 1 << 20)
        # A segment of 10 km is a real one (the longest of Minnesota: 5.3 km); 25 km is not.
        incident_roads.parse(incident_roads.build([road(1, [(0, 0), (10_000, 0)])]))
        with self.assertRaises(ValueError):
            incident_roads.parse(incident_roads.build([road(1, [(0, 0), (25_000, 0)])]))
        # Points 900 km from the middle are kept, 1,100 km are not.
        incident_roads.parse(incident_roads.build([road(1, [(0, 0), (100, 0)]), road(2, [(0, 900_000), (100, 900_000)]),
                                                   road(3, [(0, 10), (100, 10)])]))
        with self.assertRaises(ValueError):
            incident_roads.parse(incident_roads.build([road(1, [(0, 0), (100, 0)]),
                                                       road(2, [(0, 1_100_000), (100, 1_100_000)]),
                                                       road(3, [(0, 10), (100, 10)])]))

    def test_an_oversized_object_is_refused_within_its_bound(self):
        self.assertEqual(incident_roads.MAX_INFLATED, 8 << 20)
        big = gzip.compress(b'{"version": 1, "roads": [' + b" " * (incident_roads.MAX_INFLATED + 1) + b"]}")
        tracemalloc.start()
        with self.assertRaises(ValueError):
            incident_roads.parse(big)
        peak = tracemalloc.get_traced_memory()[1]
        tracemalloc.stop()
        self.assertLess(peak, incident_roads.MAX_INFLATED + (2 << 20))

    def test_cells_grow_with_the_length_of_a_segment_not_its_box(self):
        # A diagonal of 14 km: its box has 20 x 20 cells of 500 m, the segment touches some 60.
        rs = roads_of(road(1, [(0, 0), (10_000, 10_000)], oneway=False))
        self.assertLess(len(rs.grid), 120)
        # Every point within 40 m of it is found.
        for k in range(0, 10_001, 97):
            self.assertEqual(incidents.place(incident(k + 20, k - 20, "NB"), rs)[0], 1, k)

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

    def get(self, keys, now):
        return self.cache.get(keys, now)[0]

    def test_read_once_per_interval_and_parsed_once_per_content(self):
        first, problem = self.cache.get([(1, "A"), (1, "B")], 0)
        self.assertEqual((list(first), problem), ([(1, "A")], incident_roads.MISSING))
        self.assertIs(self.get([(1, "A"), (1, "B")], 599)[(1, "A")], first[(1, "A")])
        self.assertEqual(len(self.reads), 2)
        # Read again after the interval, the same bytes are not parsed again.
        self.assertIs(self.get([(1, "A")], 600)[(1, "A")], first[(1, "A")])
        self.assertEqual(len(self.reads), 3)
        self.objects[(1, "A")] = incident_roads.build([WESTBOUND])
        self.assertEqual(self.get([(1, "A")], 1200)[(1, "A")].fids, [1])
        self.assertEqual(self.cache.get([(1, "A")], 1300)[1], None)

    def test_failure_keeps_the_roads_is_told_and_is_tried_again_after_the_interval(self):
        kept = self.get([(1, "A")], 0)[(1, "A")]
        self.fail = True
        self.assertEqual(self.cache.get([(1, "A")], 700), ({(1, "A"): kept}, "OSError"))
        self.fail = False
        self.objects[(1, "A")] = b"broken"
        # Not before the interval.
        self.assertEqual(self.cache.get([(1, "A")], 701), ({(1, "A"): kept}, "OSError"))
        self.assertEqual(len(self.reads), 2)
        self.assertEqual(self.cache.get([(1, "A")], 1300), ({(1, "A"): kept}, "ValueError"))
        self.objects[(1, "A")] = incident_roads.build([WESTBOUND])
        roads, problem = self.cache.get([(1, "A")], 1900)
        self.assertEqual((roads[(1, "A")].fids, problem), ([1], None))
        self.assertEqual(len(self.reads), 4)

    def test_gone_object_and_region_drop_the_roads(self):
        self.get([(1, "A")], 0)
        del self.objects[(1, "A")]
        self.assertEqual(self.cache.get([(1, "A")], 600), ({}, incident_roads.MISSING))
        self.objects[(1, "A")] = incident_roads.build([EASTBOUND])
        self.get([(1, "A")], 1200)
        self.assertEqual(self.cache.get([], 1300), ({}, None))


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

    def test_heading_within_80_degrees_of_the_route_direction(self):
        # MnDOT's dir is the nominal direction of the route: a road at 74 degrees from it is placed.
        for bearing, placed in ((50, True), (74, True), (79, True), (85, False)):
            with self.subTest(bearing):
                rs = roads_of(at_bearing(bearing))
                got = incidents.place(incident(*along(bearing, 150, 3), "NB"), rs)
                self.assertEqual(got, (4, 0, 0) if placed else None)
        rs = roads_of(at_bearing(85))
        self.assertEqual(incidents.place(incident(*along(85, 150, 3), "EB"), rs), (4, 0, 0))

    def test_a_frontage_road_6_m_away_is_a_tie(self):
        # Eastbound, 6 m south of the eastbound carriageway, with its number: the incident 2 m south of the
        # carriageway is 4 m from the frontage road.
        frontage = road(9, [(-500, -6), (500, -6)], cls="trunk", ref="I 94")
        rs = roads_of(EASTBOUND, frontage)
        self.assertIsNone(incidents.place(incident(0, -2, "EB"), rs))
        # Roads further apart are told apart: 10 m and 16 m.
        far = road(9, [(-500, -26), (500, -26)], cls="trunk", ref="I 94")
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

    def test_a_repeated_point_at_an_end_is_still_the_end(self):
        # Road exports have segments of length 0 (a point twice), also at the end of a feature. The next feature of
        # the same road is no tie, and a piece of it is no parallel road, as without the repeated point.
        rs = roads_of(road(1, [(-500, 0), (0, 0), (0, 0)]), road(2, [(0, 0), (0, 0), (500, 0)]))
        self.assertEqual(incidents.place(incident(10, 20, "EB"), rs), (2, 1, 0))
        self.assertEqual(incidents.place(incident(-10, 20, "EB"), rs), (1, 0, 0))
        rs = roads_of(road(10, [(-500, 0), (0, 0), (0, 0)]), road(11, [(0, 0), (0, 0), (15, 0), (15, 0)]),
                      road(12, [(15, 0), (500, 0)]))
        for east in (-10, 7, 25):
            with self.subTest(east=east):
                inc = incident(east, 3.5, "EB", lanes=(2, 2))
                placement = incidents.locate(inc, rs)
                self.assertFalse(placement.parallel)
                self.assertTrue(incidents.closes(inc, placement))

    def test_the_road_of_the_route_comes_first(self):
        # The same frontage road without the number of the route: the carriageway is chosen, even when it is farther.
        frontage = road(9, [(-500, -6), (500, -6)], cls="trunk", ref="")
        rs = roads_of(EASTBOUND, frontage)
        self.assertEqual(incidents.place(incident(0, -2, "EB"), rs), (2, 0, 0))
        self.assertEqual(incidents.place(incident(0, -9, "EB"), rs), (2, 0, 0))
        # Without a road of the route, the nearest: it chooses the region; the incident is published as a point.
        placement = incidents.locate(incident(0, -9, "EB")._replace(road="T.H.7"), rs)
        self.assertEqual((placement.segment, placement.route), ((9, 0, 0), False))

    def test_ties_are_independent_of_the_order(self):
        frontage = road(9, [(-500, -6), (500, -6)], cls="trunk", ref="I 94")
        for rs in (roads_of(EASTBOUND, frontage), roads_of(frontage, EASTBOUND)):
            self.assertIsNone(incidents.place(incident(0, -3, "EB"), rs))

    def test_placement_looks_at_the_roads_nearby_only(self):
        # 200 roads of 200 segments: a placement looks at the few roads of its cell, not at the 40,000 segments.
        rs = roads_of(*[road(i, [(x, i * 100) for x in range(-5000, 5001, 50)]) for i in range(200)])
        with mock.patch.object(incidents, "_project", wraps=incidents._project) as project:
            for k in range(100):
                incidents.place(incident(k * 10 - 2500, 50 * (k % 40), "EB"), rs)
        self.assertLess(project.call_count / 100, 6 * 201)


class ClosesTest(unittest.TestCase):
    def test_only_the_main_line_with_every_travel_lane_blocked_and_placed(self):
        rs = roads_of(EASTBOUND)

        def closes(**kw):
            inc = incident(0, 2, "EB", **kw)
            return incidents.closes(inc, incidents.locate(inc, rs))

        self.assertTrue(closes(lanes=(2, 2, 2)))
        self.assertTrue(closes(lanes=(2,)))
        self.assertFalse(closes(lanes=(2, 1, 2)))
        self.assertFalse(closes(lanes=()))
        self.assertFalse(closes(lanes=(2, 2), lane_code="Exit"))
        self.assertFalse(closes(lanes=(2, 2), lane_code="mainline"))
        self.assertFalse(incidents.closes(incident(lanes=(2, 2)), None))

    def test_only_a_road_of_the_route_is_closed(self):
        # Westbound I-94, an NB incident of I-94 on it, 7-14 m from a trunk road that crosses at 45 degrees: placed on
        # the trunk road for the icon (I-94 is 90 degrees off), never closing it.
        freeway = road(1, [(500, 0), (-500, 0)], ref="I 94;US 52")
        crossing = road(2, [(-100, -110), (100, 90)], cls="trunk", ref="MN 7")
        rs = roads_of(freeway, crossing)
        for east in (-9, -4, 0):
            inc = incident(east, 0, "NB", lanes=(2, 2))
            placement = incidents.locate(inc, rs)
            self.assertEqual((placement.segment[0], placement.route), (2, False))
            self.assertFalse(incidents.closes(inc, placement))
        # An incident of a road beside the freeway that the map file has no motorway or trunk for, 12 m away.
        for name in ("C.R.81", "Bass Lake Rd", ""):
            inc = incident(0, 12, "WB", lanes=(2,))._replace(road=name)
            placement = incidents.locate(inc, rs)
            self.assertEqual((placement.segment[0], placement.route), (1, False))
            self.assertFalse(incidents.closes(inc, placement))
        # The road of the route: closed.
        for name, ref in (("I-94", "I 94;US 52"), ("T.H.100", "MN 100"), ("U.S.10", "US 10;US 169"),
                          ("I-394", "US 12")):
            with self.subTest(name):
                rs = roads_of(road(1, [(500, 0), (-500, 0)], ref=ref))
                inc = incident(0, 3, "WB", lanes=(2, 2))._replace(road=name)
                self.assertTrue(incidents.closes(inc, incidents.locate(inc, rs)))

    def test_a_road_74_degrees_off_is_placed_and_never_closed(self):
        rs = roads_of(at_bearing(74))
        inc = incident(*along(74, 150, 3), "NB", lanes=(2, 2))
        placement = incidents.locate(inc, rs)
        self.assertEqual(placement.segment, (4, 0, 0))
        self.assertAlmostEqual(placement.angle, 74, delta=1)
        self.assertFalse(incidents.closes(inc, placement))
        # Within 60 degrees it closes.
        rs = roads_of(at_bearing(55))
        inc = incident(*along(55, 150, 3), "NB", lanes=(2, 2))
        self.assertTrue(incidents.closes(inc, incidents.locate(inc, rs)))

    def test_all_lanes_blocked_on_a_link_does_not_close(self):
        rs = roads_of(road(3, [(-200, 0), (200, 0)], link=True, cls="motorway"))
        for lane_code in ("Merge", "Mainline"):
            with self.subTest(lane_code):
                inc = incident(0, 2, "EB", lane_code=lane_code, lanes=(2, 2))
                placement = incidents.locate(inc, rs)
                self.assertEqual(placement.segment, (3, 0, 0))
                self.assertFalse(incidents.closes(inc, placement))
                [e] = incidents.for_regions([inc], {(1, "A"): rs}, [(1, "A")])[(1, "A")]
                # On a link: a point.
                self.assertEqual((e.segment, e.lanes, e.closes), (None, (), False))

    def test_not_closed_beside_a_parallel_carriageway_of_the_route(self):
        # Westbound I-394 and a collector road with its number 15 m north: which carriageway the incident is on is
        # not certain enough to close one. Placed, with its lanes, but not closing.
        main = road(1, [(500, 0), (-500, 0)], ref="I 394")
        collector = road(2, [(500, 15), (-500, 15)], ref="I 394")
        rs = roads_of(main, collector)
        for north, fid in ((3.5, 1), (11.5, 2)):
            with self.subTest(north):
                inc = incident(0, north, "WB", lanes=(2, 2))._replace(road="I-394")
                placement = incidents.locate(inc, rs)
                self.assertEqual(placement.segment[0], fid)
                self.assertFalse(incidents.closes(inc, placement))
                [e] = incidents.for_regions([inc], {A: rs}, [A])[A]
                self.assertEqual((e.segment[0], e.lanes, e.closes), (fid, (2, 2), False))
        # A single carriageway closes.
        inc = incident(0, 3.5, "WB", lanes=(2, 2))._replace(road="I-394")
        self.assertTrue(incidents.closes(inc, incidents.locate(inc, roads_of(main))))
        # The other direction, a link or another road beside it do not count.
        for other in (road(2, [(-500, 15), (500, 15)], ref="I 394"), collector._replace(link=True),
                      collector._replace(ref="MN 55")):
            with self.subTest(other):
                self.assertTrue(incidents.closes(inc, incidents.locate(inc, roads_of(main, other))))
        # Nor does the next feature of the same carriageway.
        rs = roads_of(road(1, [(500, 0), (0, 0)], ref="I 394"), road(3, [(0, 0), (-500, 0)], ref="I 394"))
        for east in (-10, 0, 10):
            inc = incident(east, 3.5, "WB", lanes=(2, 2))._replace(road="I-394")
            self.assertTrue(incidents.closes(inc, incidents.locate(inc, rs)), east)

    def test_a_road_split_into_short_pieces_is_one_road(self):
        # The main line in features that meet end to end, with pieces of 15 m or two of 10 m (a bridge): every piece
        # within reach continues the nearest one, none is a second road.
        def pieces(*xs):
            return roads_of(*[road(10 + k, [(a, 0), (b, 0)]) for k, (a, b) in enumerate(zip(xs, xs[1:]))])

        for rs, easts in ((pieces(-500, 0, 15, 500), (-10, 7, 25)), (pieces(-500, 0, 10, 20, 500), (-10, 5, 15, 30)),
                          (pieces(-500, 0, 10, 20, 30, 500), (-25, 5, 15, 25, 45))):
            for east in easts:
                with self.subTest(east=east):
                    inc = incident(east, 3.5, "EB", lanes=(2, 2))
                    placement = incidents.locate(inc, rs)
                    self.assertFalse(placement.parallel)
                    self.assertTrue(incidents.closes(inc, placement))
        # A road of the route that merges into the main line 30 m further on runs beside it at the incident: which
        # of the two is blocked is not certain, as for any parallel carriageway. Whether the main line is split where
        # it merges or not.
        merging = road(20, [(-500, 15), (25, 15), (30, 0)])
        for rs in (roads_of(EASTBOUND, merging), roads_of(road(10, [(-500, 0), (30, 0)]), road(11, [(30, 0), (500, 0)]),
                                                          merging)):
            inc = incident(0, 3.5, "EB", lanes=(2, 2))
            placement = incidents.locate(inc, rs)
            self.assertEqual((placement.segment[0] in (2, 10), placement.parallel), (True, True))
            self.assertFalse(incidents.closes(inc, placement))


A, B, C = (1, "A"), (1, "B"), (1, "C")


class ForRegionsTest(unittest.TestCase):
    def regions(self, feed, roads, keys=None):
        return incidents.for_regions(feed, roads, list(roads) if keys is None else keys)

    def test_entry_fields(self):
        rs = roads_of(WESTBOUND, EASTBOUND)
        inc = incident(100, 8, "WB", lanes=(2, 2), reported=1234, kind=inf.INCIDENT_STALL)
        [e] = self.regions([inc], {A: rs})[A]
        self.assertEqual(e, inf.Entry(inf.INCIDENT_STALL, inc.lat, inc.lon, (1, 0, 0), True, 1234, (2, 2), "Debris",
                                      "I-94", "WB", "Dale St"))

    def test_a_placed_incident_belongs_to_the_region_that_places_it(self):
        a = roads_of(EASTBOUND)
        # Nearer, but it does not place it: westbound.
        b = roads_of(road(8, [(500, 1), (-500, 1)], cls="trunk"))
        inc = incident(0, 2, "EB")
        got = self.regions([inc], {A: a, B: b})
        self.assertEqual(([e.segment for e in got[A]], got[B]), ([(2, 0, 0)], []))

    def test_placed_by_two_regions_the_nearer_wins_then_the_name(self):
        near, far = roads_of(EASTBOUND), roads_of(road(5, [(-500, 10), (500, 10)]))
        inc = incident(0, 3, "EB")
        got = self.regions([inc], {A: far, B: near})
        self.assertEqual(([e.segment for e in got[B]], got[A]), ([(2, 0, 0)], []))
        got = self.regions([inc], {C: near, B: roads_of(EASTBOUND)})
        self.assertEqual((len(got[B]), got[C]), (1, []))

    def test_an_unplaced_incident_goes_to_the_region_of_the_nearest_road_within_2000_m(self):
        a = roads_of(road(1, [(-500, 0), (500, 0)]))
        b = roads_of(road(2, [(-500, 1500), (500, 1500)]))
        inc = incident(0, 700, "EB")
        got = self.regions([inc], {A: a, B: b})
        self.assertEqual(([e.segment for e in got[A]], got[B]), ([None], []))
        inc = incident(0, 800, "EB")
        got = self.regions([inc], {A: a, B: b})
        self.assertEqual((got[A], [e.segment for e in got[B]]), ([], [None]))
        # Equally far: the name that sorts first.
        south = roads_of(matcher.Road(1, True, "motorway", False, "", [(45.0, -93.31), (45.0, -93.29)]))
        north = roads_of(matcher.Road(2, True, "motorway", False, "", [(45.01, -93.31), (45.01, -93.29)]))
        middle = mndot.Incident("m", 0, 1000, "", "Mainline", "", "EB", "", 45.005, -93.3, (), True)
        got = self.regions([middle], {B: south, A: north})
        self.assertEqual((len(got[A]), got[B]), (1, []))
        # Farther than 2,000 m from every road: nowhere.
        got = self.regions([incident(0, -2100, "EB")], {A: a, B: b})
        self.assertEqual(got, {A: [], B: []})
        got = self.regions([incident(0, -1990, "EB")], {A: a, B: b})
        self.assertEqual(len(got[A]), 1)
        # Beyond the end of a road too.
        got = self.regions([incident(2600, 0, "NB")], {A: a})
        self.assertEqual(got, {A: []})
        got = self.regions([incident(2600, 0, "NB")], {A: a, B: roads_of(), C: roads_of()}, [A, B, C, (1, "D")])
        self.assertEqual(got, {A: [], B: [], C: [], (1, "D"): []})

    def test_no_incident_is_in_two_regions(self):
        rng = random.Random(7)
        regions = {}
        for k, name in enumerate("ABCD"):
            rs = []
            for i in range(30):
                x, y = rng.uniform(-3000, 3000), rng.uniform(-3000, 3000)
                bearing = rng.choice((0, 45, 90, 135, 180, 270, 300))
                rs.append(road(k * 100 + i, [(x, y)] + [along(bearing, step, 0, x, y) for step in (150, 300, 450)],
                               oneway=rng.random() < 0.7, link=rng.random() < 0.2))
            # The same road in two regions, as across a border.
            rs.append(EASTBOUND._replace(fid=900 + k))
            regions[(1, name)] = roads_of(*rs)
        feed = [incident(rng.uniform(-6000, 6000), rng.uniform(-6000, 6000), rng.choice(list(incidents.HEADINGS)),
                         name=f"i{n}", lanes=(2,)) for n in range(400)]
        feed += [incident(rng.uniform(-400, 400), rng.uniform(-3, 3), "EB", name=f"e{n}") for n in range(50)]
        got = incidents.for_regions(feed, regions, list(regions))
        where = {}
        for key, entries in got.items():
            for e in entries:
                where.setdefault((e.lat, e.lon), []).append(key)
        self.assertTrue(all(len(keys) == 1 for keys in where.values()), [k for k in where.values() if len(k) > 1])
        placed = sum(e.segment is not None for es in got.values() for e in es)
        self.assertGreater(placed, 50)
        self.assertGreater(len(where), placed)

    def test_map_versions_are_apart(self):
        a = roads_of(EASTBOUND)
        got = self.regions([incident(0, 1, "EB")], {(1, "A"): a, (2, "A"): a})
        self.assertEqual({k: len(v) for k, v in got.items()}, {(1, "A"): 1, (2, "A"): 1})

    def test_sorted_by_name(self):
        rs = roads_of(EASTBOUND)
        feed = [incident(0, 1, "EB", name="b", reported=2), incident(0, 1, "EB", name="a", reported=1),
                incident(0, 1, "EB", name="c", reported=3)]
        self.assertEqual([e.reported for e in self.regions(feed, {A: rs})[A]], [1, 2, 3])

    def test_the_feed_is_cut_to_the_5000_most_recent_before_placing(self):
        rs = roads_of(EASTBOUND)
        feed = [incident(0, 1, "EB", name=f"n{i:05d}", reported=100_000 - i) for i in range(5010)]
        seen = set()
        real = incidents.locate

        def locate(inc, roads):
            seen.add(inc.name)
            return real(inc, roads)

        with mock.patch.object(incidents, "locate", side_effect=locate), self.assertLogs(incidents.log, "WARNING"):
            incidents.for_regions(feed, {(1, "A"): rs}, [(1, "A")])
        self.assertEqual(len(seen), 5000)
        self.assertNotIn("n05000", seen)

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


class MainLineTest(unittest.TestCase):
    """Only an incident on the main line of its own road is told on a segment; every other one is a point."""

    def one(self, inc, rs) -> inf.Entry:
        [e] = incidents.for_regions([inc], {A: rs}, [A])[A]
        return e

    def test_a_ramp_incident_is_a_point_named_after_its_ramp(self):
        # A crash on the exit ramp of I-94, 25 m from the main line; the ramp has no ref, so only the main line has
        # the route.
        ramp = road(3, [(-200, -25), (200, -25)], link=True, ref="")
        rs = roads_of(EASTBOUND, ramp)
        inc = incident(0, -25, "EB", lane_code="Exit", lanes=(2,))
        self.assertTrue(incidents.locate(inc, rs).route)
        e = self.one(inc, rs)
        self.assertEqual((e.segment, e.lanes, e.closes, e.detail), (None, (), False, "Exit ramp: Debris"))
        self.assertEqual((e.lat, e.lon, e.road), (inc.lat, inc.lon, "I-94"))

    def test_an_incident_of_another_road_is_a_point(self):
        # Wayzata Blvd 20 m and Co Rd 15 30 m from I-394, which the map file has as US 12.
        i394 = road(1, [(500, 0), (-500, 0)], ref="US 12")
        rs = roads_of(i394)
        for name, north in (("Wayzata Blvd", 20), ("Co Rd 15", 30)):
            with self.subTest(name):
                inc = incident(0, north, "WB", lanes=(2,))._replace(road=name)
                e = self.one(inc, rs)
                self.assertEqual((e.segment, e.lanes, e.closes, e.detail), (None, (), False, "Debris"))
        # I-394 itself: its segment and lanes.
        e = self.one(incident(0, 3, "WB", lanes=(2, 1))._replace(road="I-394"), rs)
        self.assertEqual((e.segment, e.lanes, e.closes), ((1, 0, 0), (2, 1), False))

    def test_an_incident_of_a_side_road_or_the_express_lanes_of_the_route_is_a_point(self):
        # MnDOT's corridors 'I-94 CD', 'I-394 Rev', 'I-94 Byp' have the number of the main line but are not it.
        rs = roads_of(EASTBOUND._replace(ref="I 94;I 394"))
        for name in ("I-94 CD", "I-94 CD2", "I-394 Rev", "I-94 Byp"):
            with self.subTest(name):
                e = self.one(incident(0, 2, "EB", lanes=(2, 2))._replace(road=name), rs)
                self.assertEqual((e.segment, e.lanes, e.closes, e.road), (None, (), False, name))

    def test_the_main_line_of_the_route_keeps_its_segment_and_lanes(self):
        e = self.one(incident(100, 8, "WB", lanes=(1, 0)), roads_of(WESTBOUND, EASTBOUND))
        self.assertEqual((e.segment, e.lanes, e.closes, e.detail), ((1, 0, 0), (1, 0), False, "Debris"))

    def test_the_lane_code_in_words(self):
        rs = roads_of(EASTBOUND)
        for code, detail, words in (("Exit", "Crash", "Exit ramp: Crash"), ("Merge", "Stall", "Entrance ramp: Stall"),
                                    ("CD Lane", "", "Collector road"), ("Shoulder", "Debris", "Shoulder: Debris"),
                                    ("Wrong Way", "", "Exit ramp"),
                                    ("Odd\x00 \u202eCode", "Debris", "Odd Code: Debris"),
                                    ("", "Debris", "Debris"), ("Mainline", "Debris", "Debris")):
            with self.subTest(code):
                inc = incident(0, 2, "EB", lane_code=code, lanes=(2,))._replace(detail=detail)
                e = self.one(inc, rs)
                self.assertEqual(e.detail, words)
                if code != "Mainline":
                    self.assertEqual((e.segment, e.lanes), (None, ()))
        # A long lane code does not push out the detail: its words are cut to 24 bytes.
        e = self.one(incident(0, 2, "EB", lane_code="Q" * 100)._replace(detail="Crash"), rs)
        self.assertEqual(e.detail, "Q" * 24 + ": Crash")
        # Unplaced too.
        e = self.one(incident(0, 300, "EB", lane_code="Exit"), rs)
        self.assertEqual((e.segment, e.detail), (None, "Exit ramp: Debris"))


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
