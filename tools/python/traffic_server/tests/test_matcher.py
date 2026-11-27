import io
import unittest

from traffic_server import matcher, mndot


def node(name, lat, lon, station=None, node_type="Station", limit=60.0):
    return mndot.Node(name, node_type, station, lat, lon, limit, True)


def road(fid, points, oneway=True, cls="trunk", link=False, ref="I 35W"):
    return matcher.Road(fid, oneway, cls, link, ref, points)


def line(lat0, lat1, lon, n):
    return [(lat0 + (lat1 - lat0) * i / n, lon) for i in range(n + 1)]


# A northbound freeway of 4.4 km with a station at each end and one in the middle.
NB = mndot.Corridor(
    "I-35W",
    "NB",
    [
        node("n1", 44.90, -93.25, "S1"),
        node("n2", 44.91, -93.25),
        node("n3", 44.92, -93.25, "S2"),
        node("n4", 44.93, -93.25),
        node("n5", 44.94, -93.25, "S3"),
    ],
)


class RouteNumberTest(unittest.TestCase):
    def test_route_number(self):
        self.assertEqual(matcher.route_number("I-35W"), "35W")
        self.assertEqual(matcher.route_number("U.S.169"), "169")
        self.assertEqual(matcher.route_number("T.H.62"), "62")
        self.assertEqual(matcher.route_number("C.S.A.H.12"), "12")
        self.assertEqual(matcher.route_number("Bassett Dr"), None)
        self.assertEqual(matcher.route_number("W 7th St"), None)

    def test_ref_numbers(self):
        self.assertEqual(matcher.ref_numbers("I 94;US:US/52"), {"94", "52"})
        self.assertEqual(matcher.ref_numbers("CR 42;42"), {"42"})
        self.assertEqual(matcher.ref_numbers("I 35W"), {"35W"})
        self.assertEqual(matcher.ref_numbers(""), set())


class MatcherTest(unittest.TestCase):
    def match(self, roads, corridors=(NB,)):
        return matcher.match(list(corridors), roads, matcher.Params())

    def test_segments_go_to_the_nearest_station(self):
        m = self.match([road(10, line(44.90, 44.94, -93.25, 8))])
        self.assertEqual(m["S1"].limit_mph, 60.0)
        self.assertEqual(m["S1"].runs, [(10, 0, 2, False)])
        self.assertEqual(m["S2"].runs, [(10, 2, 4, False)])
        self.assertEqual(m["S3"].runs, [(10, 6, 2, False)])

    def test_the_other_carriageway_is_not_matched(self):
        southbound = road(11, line(44.94, 44.90, -93.2503, 8))
        m = self.match([southbound])
        self.assertEqual([s.runs for s in m.values()], [[], [], []])

    def test_two_way_road_is_matched_in_the_direction_of_the_corridor(self):
        m = self.match([road(12, line(44.94, 44.90, -93.25, 8), oneway=False)])
        self.assertEqual(m["S3"].runs, [(12, 0, 2, True)])
        self.assertEqual(m["S1"].runs, [(12, 6, 2, True)])

    def test_ramps_and_roads_with_another_number_are_not_matched(self):
        ramp = road(13, line(44.90, 44.94, -93.2501, 8), link=True)
        frontage = road(14, line(44.90, 44.94, -93.2502, 8), ref="")
        other = road(15, line(44.90, 44.94, -93.2501, 8), ref="MN 65")
        m = self.match([ramp, frontage, other])
        self.assertEqual([s.runs for s in m.values()], [[], [], []])

    def test_road_far_from_the_corridor_is_not_matched(self):
        # 80 m to the east.
        m = self.match([road(16, line(44.90, 44.94, -93.249, 8))])
        self.assertEqual([s.runs for s in m.values()], [[], [], []])

    def test_crossing_road_is_not_matched(self):
        crossing = road(17, [(44.92, -93.2505), (44.92, -93.2495)], ref="I 35W")
        m = self.match([crossing])
        self.assertEqual([s.runs for s in m.values()], [[], [], []])

    def test_named_street_needs_no_number(self):
        street = mndot.Corridor("Bassett Dr", "NB", NB.nodes)
        m = self.match([road(18, line(44.90, 44.94, -93.25, 8), cls="secondary", ref="")], [street])
        self.assertEqual(m["S2"].runs, [(18, 2, 4, False)])

    def test_gap_in_the_corridor_is_not_bridged(self):
        # Two stations 110 km apart: nothing in between belongs to either.
        far = mndot.Corridor("I-35", "NB", [node("a", 44.0, -93.25, "A"), node("b", 45.0, -93.25, "B")])
        m = self.match([road(19, line(44.49, 44.51, -93.25, 4), ref="I 35")], [far])
        self.assertEqual([s.runs for s in m.values()], [[], []])

    def test_station_reaches_a_limited_distance(self):
        # Shape nodes continue for 11 km after the only station.
        nodes = [node("a", 44.90, -93.25, "A")] + [node(f"n{i}", 44.90 + 0.01 * i, -93.25) for i in range(1, 11)]
        m = self.match([road(20, line(44.90, 45.00, -93.25, 20))], [mndot.Corridor("I-35W", "NB", nodes)])
        (fid, first, count, reverse), = m["A"].runs
        self.assertEqual((fid, first, reverse), (20, 0, False))
        # 555 m per segment, 3 km of reach.
        self.assertEqual(count, 5)

    def test_inactive_station_and_ramp_nodes(self):
        nodes = list(NB.nodes)
        nodes[2] = mndot.Node("n3", "Station", "S2", 44.92, -93.25, 60.0, False)
        # An entrance node is next to the road, not on it; it must not bend the corridor.
        nodes.insert(1, node("e", 44.905, -93.2520, node_type="Entrance"))
        m = self.match([road(21, line(44.90, 44.94, -93.25, 8))], [mndot.Corridor("I-35W", "NB", nodes)])
        self.assertNotIn("S2", m)
        self.assertEqual(m["S1"].runs, [(21, 0, 4, False)])
        self.assertEqual(m["S3"].runs, [(21, 4, 4, False)])

    def test_load_roads(self):
        text = "60\t1\ttrunk\t0\tI 35\t44.5,-93.2;44.6,-93.2\n61\t0\tsecondary\t1\t\t44.5,-93.3;44.6,-93.3;44.7,-93.3\n"
        roads = matcher.load_roads(io.StringIO(text))
        self.assertEqual(roads[0], matcher.Road(60, True, "trunk", False, "I 35", [(44.5, -93.2), (44.6, -93.2)]))
        self.assertEqual((roads[1].oneway, roads[1].link, roads[1].ref, len(roads[1].points)), (False, True, "", 3))

    def test_json_round_trip(self):
        m = self.match([road(10, line(44.90, 44.94, -93.25, 8))])
        self.assertEqual(matcher.from_json(matcher.to_json(m)), m)


if __name__ == "__main__":
    unittest.main()
