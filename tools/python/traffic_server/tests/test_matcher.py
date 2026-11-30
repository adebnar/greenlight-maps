import io
import math
import random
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


# Synthetic geometry in metres east and north of a point in Minneapolis.
LAT0, LON0 = 44.9, -93.3


def at(x, y):
    return (LAT0 + y / 111320.0, LON0 + x / (111320.0 * math.cos(math.radians(LAT0))))


def corridor(route, direction, nodes):
    """|nodes| are (x, y), (x, y, station id) or (x, y, station id, node type)."""
    out = []
    for i, (x, y, *rest) in enumerate(nodes):
        station = rest[0] if rest else None
        out.append(node(f"n{i}", *at(x, y), station, rest[1] if len(rest) > 1 else "Station"))
    return mndot.Corridor(route, direction, out)


def along(x0, x1, step, y=lambda x: 0.0):
    """The points of a road from x0 to x1; |y| is a number or a function of x."""
    f = y if callable(y) else (lambda x: y)
    n = round(abs(x1 - x0) / step)
    return [at(x0 + (x1 - x0) * i / n, f(x0 + (x1 - x0) * i / n)) for i in range(n + 1)]


def owners(matching):
    """(feature, segment, reverse) -> station. No segment of a direction may have two stations."""
    out = {}
    for sid, st in matching.items():
        for fid, first, count, reverse in st.runs:
            for idx in range(first, first + count):
                assert (fid, idx, reverse) not in out, (fid, idx, reverse, sid, out[(fid, idx, reverse)])
                out[(fid, idx, reverse)] = sid
    return out


def stations_of(matching, fid, reverse=False):
    """The station of every matched segment of a feature, in the order of the segments."""
    return [sid for (f, idx, r), sid in sorted(owners(matching).items()) if f == fid and r == reverse]


EXPRESS = "I 394 EXPR;US:I:Express/394"


class RouteNumberTest(unittest.TestCase):
    def test_parse_route(self):
        self.assertEqual(matcher.parse_route("I-35W"), ("35W", matcher.MAIN))
        self.assertEqual(matcher.parse_route("I-35W CD"), ("35W", matcher.SIDE))
        self.assertEqual(matcher.parse_route("I-394 CD2"), ("394", matcher.SIDE))
        self.assertEqual(matcher.parse_route("T.H.77 CD 2"), ("77", matcher.SIDE))
        self.assertEqual(matcher.parse_route("T.H.55 CD"), ("55", matcher.SIDE))
        self.assertEqual(matcher.parse_route("I-394 Rev"), ("394", matcher.EXPRESS))
        self.assertEqual(matcher.parse_route("Bassett Dr"), (None, matcher.MAIN))
        self.assertEqual(matcher.parse_route("Elm Creek RA"), (None, matcher.MAIN))
        self.assertEqual(matcher.route_number("I-394 Rev"), "394")

    def test_is_express(self):
        self.assertTrue(matcher.is_express(EXPRESS))
        self.assertFalse(matcher.is_express("I 394"))
        self.assertFalse(matcher.is_express("US 169 BUS;CR 101;101;US:US:Business/169"))
        self.assertFalse(matcher.is_express(""))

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
        # 160 m to the east.
        m = self.match([road(16, line(44.90, 44.94, -93.248, 8))])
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

    def test_station_on_an_entrance_is_kept_without_segments(self):
        nodes = list(NB.nodes)
        nodes.insert(1, node("e", 44.905, -93.2501, "E1", node_type="Entrance"))
        m = self.match([road(22, line(44.90, 44.94, -93.25, 8))], [mndot.Corridor("I-35W", "NB", nodes)])
        self.assertEqual(m["E1"], matcher.Station(60.0, []))
        # It is not a point of the corridor either: the segments go to the stations on the road as before.
        self.assertEqual(m["S1"].runs, [(22, 0, 2, False)])
        self.assertEqual(m["S2"].runs, [(22, 2, 4, False)])

    def test_coincident_nodes(self):
        c = corridor("I-35W", "EB", [(0, 0, "A"), (0, 0, "A2"), (0, 0), (1000, 0, "B"), (1000, 0, "B2")])
        m = self.match([road(23, along(0, 1000, 100))], [c])
        self.assertEqual(stations_of(m, 23), ["A"] * 5 + ["B"] * 5)
        self.assertEqual((m["A2"].runs, m["B2"].runs), ([], []))

    def test_station_id_on_two_nodes_is_one_station(self):
        first = corridor("I-35W", "EB", [(0, 0, "D"), (1000, 0)])
        second = mndot.Corridor("I-94", "EB", [n._replace(limit_mph=45.0) for n in corridor("", "", [(0, 500, "D"), (1000, 500)]).nodes])
        roads = [road(24, along(0, 1000, 500)), road(25, along(0, 1000, 500, 500.0), ref="I 94")]
        for corridors in ([first, second], [second, first]):
            m = self.match(roads, corridors)
            self.assertEqual(m["D"].runs, [(24, 0, 2, False), (25, 0, 2, False)])
            # The limit of the first node in the configuration.
            self.assertEqual(m["D"].limit_mph, corridors[0].nodes[0].limit_mph)
        self.assertIn("more than one node: D", matcher.report([first, second], m))

    def test_load_roads(self):
        text = "60\t1\ttrunk\t0\tI 35\t44.5,-93.2;44.6,-93.2\n61\t0\tsecondary\t1\t\t44.5,-93.3;44.6,-93.3;44.7,-93.3\n"
        roads = matcher.load_roads(io.StringIO(text))
        self.assertEqual(roads[0], matcher.Road(60, True, "trunk", False, "I 35", [(44.5, -93.2), (44.6, -93.2)]))
        self.assertEqual((roads[1].oneway, roads[1].link, roads[1].ref, len(roads[1].points)), (False, True, "", 3))

    def test_motorway_matches_as_trunk_did(self):
        trunk = self.match([road(10, line(44.90, 44.94, -93.25, 8), cls="trunk")])
        self.assertTrue(any(st.runs for st in trunk.values()))
        self.assertEqual(self.match([road(10, line(44.90, 44.94, -93.25, 8), cls="motorway")]), trunk)

    def test_load_motorway(self):
        roads = matcher.load_roads(io.StringIO("60\t1\tmotorway\t0\tI 35\t44.5,-93.2;44.6,-93.2\n"))
        self.assertEqual(roads[0].cls, "motorway")

    def test_json_round_trip(self):
        m = self.match([road(10, line(44.90, 44.94, -93.25, 8))])
        self.assertEqual(matcher.from_json(matcher.to_json(m)), m)


class RouteFilterTest(unittest.TestCase):
    def match(self, roads, corridors, params=matcher.Params()):
        return matcher.match(list(corridors), roads, params)

    # The line of the express lanes passes closer to the main road than the line of the main road itself.
    MAIN = corridor("I-394", "EB", [(0, -20, "M1"), (1000, -20), (2000, -20, "M2")])
    REV = corridor("I-394 Rev", "EB", [(0, 5, "R1"), (1000, 5), (2000, 5, "R2")])
    MAIN_ROAD = road(30, along(0, 2000, 100), ref="I 394")
    EXPRESS_ROAD = road(31, along(0, 2000, 100, 15.0), ref=EXPRESS, oneway=False)

    def test_side_road_corridor_does_not_take_the_main_road(self):
        for corridors in ([self.MAIN, self.REV], [self.REV, self.MAIN]):
            m = self.match([self.MAIN_ROAD, self.EXPRESS_ROAD], corridors)
            self.assertEqual(stations_of(m, 30), ["M1"] * 10 + ["M2"] * 10)
            self.assertEqual(stations_of(m, 31), ["R1"] * 10 + ["R2"] * 10)
            # The express lanes are two-way on the map; an eastbound corridor says nothing about westbound.
            self.assertEqual(stations_of(m, 31, reverse=True), [])

    def test_side_road_corridor_does_not_take_the_main_road_where_its_corridor_has_a_hole(self):
        # The line of the main road is too far from the road between x = 600 and 1400.
        main = corridor("I-394", "EB", [(0, -20, "M1"), (500, -20), (1000, -200), (1500, -20), (2000, -20, "M2")])
        m = self.match([self.MAIN_ROAD, self.EXPRESS_ROAD], [main, self.REV])
        self.assertEqual(stations_of(m, 30), ["M1"] * 10 + ["M2"] * 10)
        self.assertEqual(stations_of(m, 31), ["R1"] * 10 + ["R2"] * 10)

    def test_express_lanes_do_not_take_the_speed_of_the_main_road(self):
        m = self.match([self.MAIN_ROAD, self.EXPRESS_ROAD], [self.MAIN])
        self.assertEqual(len(stations_of(m, 30)), 20)
        self.assertEqual(stations_of(m, 31), [])

    def test_express_lanes_are_not_a_collector_road(self):
        # The collector road passes nearer to the express lanes than their own corridor, and has no station nearby.
        cd = corridor("I-394 CD", "EB", [(500, 15), (1500, 15)])
        m = self.match([self.MAIN_ROAD, self.EXPRESS_ROAD], [cd, self.MAIN, self.REV])
        self.assertEqual(stations_of(m, 31), ["R1"] * 10 + ["R2"] * 10)
        cd = corridor("I-394 CD", "EB", [(500, 15, "C1"), (1500, 15)])
        m = self.match([self.MAIN_ROAD, self.EXPRESS_ROAD], [cd, self.MAIN, self.REV])
        self.assertEqual((stations_of(m, 31), m["C1"].runs), (["R1"] * 10 + ["R2"] * 10, []))

    def test_side_road_corridor_needs_its_number(self):
        cd = corridor("T.H.55 CD", "EB", [(0, 0, "C1"), (2000, 0, "C2")])
        m = self.match([road(32, along(0, 2000, 100), ref="MN 5"), road(33, along(0, 2000, 100, 10.0), ref="")], [cd])
        self.assertEqual(owners(m), {})
        # With the number, and no corridor of the main road, the road is its own.
        m = self.match([road(34, along(0, 2000, 100), ref="MN 55")], [cd])
        self.assertEqual(stations_of(m, 34), ["C1"] * 10 + ["C2"] * 10)

    def test_alias(self):
        # I-394 west of I-494 is only US 12 on the map.
        i394 = corridor("I-394", "EB", [(0, 0, "A"), (2000, 0, "B")])
        us12 = road(35, along(0, 2000, 100), ref="US 12")
        self.assertEqual(stations_of(self.match([us12], [i394]), 35), ["A"] * 10 + ["B"] * 10)
        self.assertEqual(owners(self.match([us12], [i394], matcher.Params(aliases=()))), {})
        # No other corridor takes US 12 without the number.
        self.assertEqual(owners(self.match([us12], [corridor("I-494", "EB", [(0, 0, "A"), (2000, 0, "B")])])), {})

    def test_own_number_goes_before_alias(self):
        i394 = corridor("I-394", "EB", [(0, 0, "A"), (2000, 0, "B")])
        us12 = corridor("U.S.12", "EB", [(0, 30, "C"), (2000, 30, "D")])
        for corridors in ([i394, us12], [us12, i394]):
            m = self.match([road(36, along(0, 2000, 100), ref="US 12")], corridors)
            self.assertEqual(stations_of(m, 36), ["C"] * 10 + ["D"] * 10)

    def test_county_road_with_the_number_continues_the_corridor(self):
        # MN 62 goes on as County Road 62 west of I-494, and so do the nodes of T.H.62.
        th62 = corridor("T.H.62", "EB", [(0, 0, "A"), (2000, 0, "B")])
        m = self.match([road(37, along(0, 1000, 100), ref="CR 62;62", cls="primary"), road(38, along(1000, 2000, 100), ref="MN 62")], [th62])
        self.assertEqual(stations_of(m, 37) + stations_of(m, 38), ["A"] * 10 + ["B"] * 10)


class CurveTest(unittest.TestCase):
    def match(self, roads, corridors, params=matcher.Params()):
        return matcher.match(list(corridors), roads, params)

    def test_curved_road_between_distant_nodes(self):
        # The road is up to 70 m from the straight line between two nodes 800 m apart.
        c = corridor("I-35W", "EB", [(0, 0, "A"), (800, 0, "B")])
        curve = along(0, 800, 50, lambda x: 70 * math.sin(math.pi * x / 800))
        m = self.match([road(40, curve)], [c])
        self.assertEqual(stations_of(m, 40), ["A"] * 8 + ["B"] * 8)
        # The other carriageway and a road without the number stay out, however wide the limit.
        m = self.match([road(41, curve[::-1]), road(42, curve, ref="MN 65")], [c])
        self.assertEqual(owners(m), {})

    def test_wide_limit_is_for_roads_with_the_number(self):
        street = corridor("Bassett Dr", "EB", [(0, 0, "A"), (800, 0, "B")])
        m = self.match([road(43, along(0, 800, 50, 60.0), ref="")], [street])
        self.assertEqual(owners(m), {})
        m = self.match([road(43, along(0, 800, 50, 60.0))], [corridor("I-35W", "EB", [(0, 0, "A"), (800, 0, "B")])])
        self.assertEqual(len(stations_of(m, 43)), 16)
        m = self.match([road(43, along(0, 800, 50, 90.0))], [corridor("I-35W", "EB", [(0, 0, "A"), (800, 0, "B")])])
        self.assertEqual(owners(m), {})

    def bend(self, x):
        return 150 * math.sin(math.pi * x / 800) if 0 < x < 800 else 0.0

    def test_hole_along_a_feature_is_filled(self):
        # In the bend the road is up to 150 m from the line and turns more than 30 degrees away from it.
        c = corridor("I-35W", "EB", [(-400, 0, "A"), (0, 0), (800, 0), (1200, 0, "B")])
        m = self.match([road(44, along(-400, 1200, 50, self.bend))], [c])
        got = stations_of(m, 44)
        self.assertEqual(len(got), 32)
        self.assertEqual((got[:15], got[17:]), (["A"] * 15, ["B"] * 15))

    def test_hole_of_a_two_way_road_is_filled_in_the_direction_of_the_corridor(self):
        c = corridor("I-35W", "EB", [(-400, 0, "A"), (0, 0), (800, 0), (1200, 0, "B")])
        m = self.match([road(45, along(1200, -400, 50, self.bend), oneway=False)], [c])
        got = stations_of(m, 45, reverse=True)
        self.assertEqual(len(got), 32)
        self.assertEqual((got[:15], got[17:]), (["B"] * 15, ["A"] * 15))
        self.assertEqual(stations_of(m, 45), [])

    def test_filled_segments_keep_the_reach_of_the_station(self):
        # The only station is 3 km before the middle of the bend.
        c = corridor("I-35W", "EB", [(-2600, 0, "A"), (0, 0), (800, 0), (1200, 0)])
        m = self.match([road(46, along(-400, 1200, 50, self.bend))], [c])
        self.assertEqual(m["A"].runs, [(46, 0, 16, False)])

    def test_hole_between_two_pieces_of_a_corridor_is_not_filled(self):
        # The nodes at 500 and 6500 are too far apart to be connected.
        c = corridor("I-35W", "EB", [(0, 0, "A"), (500, 0), (6500, 0), (7000, 0, "B")])
        m = self.match([road(47, along(0, 7000, 250))], [c])
        self.assertEqual(m["A"].runs, [(47, 0, 2, False)])
        self.assertEqual(m["B"].runs, [(47, 26, 2, False)])

    # A feature that leaves the line at once and runs 120 m beside it: no segment of it is found by itself.
    C = corridor("I-35W", "EB", [(-400, 0, "A"), (0, 0), (800, 0), (1200, 0, "B")])

    def beside(self, x0=0, x1=800, y=120.0):
        return [at(x0, 0)] + along(x0 + 50, x1 - 50, 50, y) + [at(x1, 0)]

    def three(self, middle=None, **kwargs):
        middle = middle or road(51, self.beside(), **kwargs)
        return [road(50, along(-400, 0, 50)), middle, road(52, along(800, 1200, 50))]

    def test_feature_beside_the_line_is_not_found_by_itself(self):
        m = self.match(self.three()[1:], [self.C])
        self.assertEqual((stations_of(m, 51), stations_of(m, 52)), ([], ["B"] * 8))

    def test_hole_of_a_whole_feature_between_two_others_is_filled(self):
        m = self.match(self.three(), [self.C])
        got = stations_of(m, 51)
        self.assertEqual((len(got), got[:7], got[9:]), (16, ["A"] * 7, ["B"] * 7))
        self.assertEqual((stations_of(m, 50), stations_of(m, 52)), (["A"] * 8, ["B"] * 8))

    def test_hole_over_several_features_is_filled_whatever_their_order(self):
        roads = [
            road(52, along(800, 1200, 50)),
            road(53, along(400, 750, 50, 120.0) + [at(800, 0)]),
            road(51, [at(0, 0)] + along(50, 400, 50, 120.0)),
            road(50, along(-400, 0, 50)),
        ]
        m = self.match(roads, [self.C])
        self.assertEqual((stations_of(m, 51), stations_of(m, 53)), (["A"] * 8, ["B"] * 8))

    def test_hole_over_a_two_way_feature_is_filled_in_the_direction_of_the_corridor(self):
        m = self.match(self.three(road(51, self.beside()[::-1], oneway=False)), [self.C])
        got = stations_of(m, 51, reverse=True)
        self.assertEqual((len(got), got[:7], got[9:]), (16, ["B"] * 7, ["A"] * 7))
        self.assertEqual(stations_of(m, 51), [])

    def test_hole_is_not_filled_where_the_road_forks(self):
        m = self.match(self.three() + [road(54, self.beside(y=-120.0))], [self.C])
        self.assertEqual((stations_of(m, 51), stations_of(m, 54)), ([], []))

    def test_fork_to_a_road_of_another_number_or_a_link_does_not_stop_the_fill(self):
        other = road(54, self.beside(y=-120.0), ref="MN 65")
        ramp = road(55, self.beside(y=-150.0), link=True)
        m = self.match(self.three() + [other, ramp], [self.C])
        self.assertEqual(len(stations_of(m, 51)), 16)
        self.assertEqual((stations_of(m, 54), stations_of(m, 55)), ([], []))

    def test_hole_is_not_filled_through_a_road_of_another_number_or_a_link(self):
        for kwargs in ({"ref": "MN 65"}, {"link": True}):
            m = self.match(self.three(**kwargs), [self.C])
            self.assertEqual(stations_of(m, 51), [], kwargs)

    def test_hole_is_not_filled_by_a_road_much_longer_than_the_corridor(self):
        # 800 m along the corridor, 2 km along the road.
        m = self.match(self.three(road(51, self.beside(y=600.0))), [self.C])
        self.assertEqual(stations_of(m, 51), [])

    def test_hole_over_features_is_not_filled_between_two_pieces_of_a_corridor(self):
        c = corridor("I-35W", "EB", [(-400, 0, "A"), (0, 0), (5800, 0), (6200, 0, "B")])
        roads = [road(50, along(-400, 0, 50)), road(51, self.beside(0, 5800)), road(52, along(5800, 6200, 50))]
        m = self.match(roads, [c])
        self.assertEqual(stations_of(m, 51), [])

    def test_hole_over_features_longer_than_the_gap_of_nodes_is_not_filled(self):
        c = corridor("I-35W", "EB", [(-400, 0, "A"), (0, 0), (4900, 0), (5300, 0, "B")])
        roads = [road(50, along(-400, 0, 50)), road(51, self.beside(0, 4900)), road(52, along(4900, 5300, 50))]
        self.assertEqual(stations_of(self.match(roads, [c]), 51), [])
        c = corridor("I-35W", "EB", [(-400, 0, "A"), (0, 0), (4500, 0), (4900, 0, "B")])
        roads = [road(50, along(-400, 0, 50)), road(51, self.beside(0, 4500)), road(52, along(4500, 4900, 50))]
        self.assertEqual(len(stations_of(self.match(roads, [c]), 51)), 90)

    def test_hole_is_filled_from_a_two_way_feature_against_its_direction(self):
        roads = [
            road(50, along(0, -400, 50), oneway=False),
            road(51, self.beside()[::-1], oneway=False),
            road(52, along(1200, 800, 50), oneway=False),
        ]
        m = self.match(roads, [self.C])
        got = stations_of(m, 51, reverse=True)
        self.assertEqual((len(got), got[:7], got[9:]), (16, ["B"] * 7, ["A"] * 7))

    def test_hole_is_not_filled_against_a_one_way_feature(self):
        m = self.match(self.three(road(51, self.beside()[::-1])), [self.C])
        self.assertEqual(owners(m).keys() & {(51, i, r) for i in range(16) for r in (False, True)}, set())

    def test_hole_is_not_filled_up_to_a_segment_of_another_corridor(self):
        # The corridor of the road ends where the hole begins; behind the hole another one of its number begins.
        a = corridor("I-35W", "EB", [(-400, 0, "A"), (0, 0)])
        b = corridor("I-35W", "EB", [(800, 0), (1200, 0, "B")])
        m = self.match(self.three(), [a, b])
        self.assertEqual(stations_of(m, 51), [])

    def test_hole_where_two_roads_of_the_corridor_join_does_not_depend_on_the_order_of_the_roads(self):
        # A second road of the number joins at x = 0, from a part of the corridor that is 100 m longer.
        c = corridor("I-35W", "EB", [(-400, 0, "A"), (0, 0), (800, 0), (1200, 0, "B")])
        joining = road(56, [at(-300, -60), at(-200, -60), at(-100, -60), at(0, 0)])
        roads = self.three() + [joining]
        want = owners(self.match(roads, [c]))
        self.assertEqual(len([k for k in want if k[0] == 51]), 16)
        for other in (roads[::-1], roads[1:] + roads[:1], [roads[3], roads[0], roads[2], roads[1]]):
            self.assertEqual(owners(self.match(other, [c])), want)

    def test_filled_feature_keeps_the_reach_of_the_station(self):
        # The only station is 3 km before the middle of the feature.
        c = corridor("I-35W", "EB", [(-2600, 0, "A"), (0, 0), (800, 0), (1200, 0)])
        m = self.match([road(50, along(-2600, 0, 50)), *self.three()[1:]], [c])
        self.assertEqual(m["A"].runs, [(50, 0, 52, False), (51, 0, 8, False)])


class GridTest(unittest.TestCase):
    def test_cell_size_does_not_change_the_result(self):
        # Around latitude and longitude 0 a metre is 1 / 111320 of a degree both ways, and with cells of 100 m the
        # middles of these roads are on the borders and corners of cells, on both sides of zero.
        def deg(x, y):
            return (y / 111320.0, x / 111320.0)

        nodes = [mndot.Node(f"n{i}", "Station", f"S{i}", *deg(x, 0), 60.0, True) for i, x in enumerate(range(-1000, 1001, 250))]
        corridors = [
            mndot.Corridor("I-35W", "EB", nodes),
            mndot.Corridor("I-35W", "WB", [n._replace(station_id="W" + n.station_id, lat=deg(0, 30)[0]) for n in reversed(nodes)]),
        ]
        roads = []
        for i, y in enumerate((-100, -80, -50, 0, 30, 50, 80, 100)):
            roads.append(road(100 + i, [deg(x, y) for x in range(-1100, 1101, 200)], oneway=i % 2 == 0))
            roads.append(road(200 + i, [deg(x, y) for x in range(1150, -1151, -100)], oneway=i % 3 == 0))
        brute = matcher.match(corridors, roads, matcher.Params(cell_m=1e9))
        self.assertGreater(len(owners(brute)), 100)
        for cell in (100.0, 50.0, 250.0, 33.0, 1000.0):
            self.assertEqual(matcher.match(corridors, roads, matcher.Params(cell_m=cell)), brute, cell)


class InvariantTest(unittest.TestCase):
    def test_no_segment_has_two_stations(self):
        rnd = random.Random(1)
        corridors = [
            corridor("I-394", "EB", [(x, 0, f"E{x}") for x in range(0, 4001, 500)]),
            corridor("I-394", "WB", [(x, 25, f"W{x}") for x in range(4000, -1, -500)]),
            corridor("I-394 Rev", "EB", [(x, 12, f"RE{x}") for x in range(0, 4001, 1000)]),
            corridor("I-394 Rev", "WB", [(x, 13, f"RW{x}") for x in range(4000, -1, -1000)]),
            corridor("I-394 CD", "EB", [(x, -30, f"CD{x}") for x in range(1000, 3001, 500)]),
            corridor("U.S.12", "EB", [(x, 5, f"U{x}") for x in range(2000, 6001, 500)]),
            corridor("Bassett Dr", "EB", [(x, -10, f"B{x}") for x in range(0, 4001, 2000)]),
            # The same stations once more.
            corridor("I-394", "EB", [(x, 3, f"E{x}") for x in range(0, 4001, 500)]),
        ]
        roads = []
        for fid in range(300):
            x0, y0 = rnd.uniform(-200, 5000), rnd.uniform(-120, 120)
            step = rnd.choice((-1, 1)) * rnd.uniform(5, 120)
            wave = rnd.uniform(0, 150)
            points = [at(x0 + i * step, y0 + wave * math.sin(i / 3.0)) for i in range(rnd.randint(2, 30))]
            if rnd.random() < 0.1:
                points.insert(1, points[1])
            ref = rnd.choice(("I 394", "I 394", EXPRESS, "US 12", "I 394;US 12", "", "MN 55"))
            roads.append(road(fid, points, oneway=rnd.random() < 0.6, ref=ref, link=rnd.random() < 0.1))
        m = matcher.match(corridors, roads, matcher.Params())
        self.assertGreater(len(owners(m)), 500)
        for st in m.values():
            self.assertEqual(st.runs, sorted(st.runs))
            for (f0, a0, n0, r0), (f1, a1, n1, r1) in zip(st.runs, st.runs[1:]):
                self.assertFalse((f0, r0) == (f1, r1) and a0 + n0 >= a1, st.runs)
        self.assertEqual(matcher.match(corridors, roads, matcher.Params()), m)
        self.assertEqual(matcher.from_json(matcher.to_json(m)), m)


class NearTest(unittest.TestCase):
    """The neighbours of a station on its corridor, for estimating it when it has no speed (runs.estimates())."""

    def match(self, nodes, roads):
        return matcher.match([corridor("I-35W", "EB", nodes)], roads, matcher.Params())

    def test_every_station_gets_its_neighbours_and_their_distances(self):
        m = self.match([(0, 0, "A"), (600, 0, "B"), (1000, 0), (1500, 0, "C"), (2500, 0, "D")],
                       [road(10, along(0, 2500, 100))])
        self.assertEqual(m["A"].near, (None, ("B", 600)))
        self.assertEqual(m["B"].near, (("A", 600), ("C", 900)))
        self.assertEqual(m["C"].near, (("B", 900), ("D", 1000)))
        self.assertEqual(m["D"].near, (("C", 1000), None))

    def test_the_distance_is_along_the_line_through_the_nodes(self):
        m = self.match([(0, 0, "A"), (300, 400), (600, 0, "B")],
                       [road(10, along(0, 600, 100, lambda x: (300 - abs(x - 300)) * 4 / 3))])
        self.assertEqual(m["A"].near[1][0], "B")
        self.assertAlmostEqual(m["A"].near[1][1], 1000, delta=1)

    def test_a_station_on_an_entrance_is_passed_over(self):
        m = self.match([(0, 0, "A"), (500, 60, "E", "Entrance"), (1000, 0, "B")], [road(10, along(0, 1000, 100))])
        self.assertEqual(m["A"].near, (None, ("B", 1000)))
        self.assertEqual(m["B"].near, (("A", 1000), None))
        # It has no segments, so there is nothing to estimate for it.
        self.assertEqual(m["E"], matcher.Station(60.0, []))

    def test_a_station_without_segments_is_passed_over_and_its_distance_counted(self):
        # M is on the road, but the map has no road there.
        m = self.match([(0, 0, "A"), (4000, 0, "M"), (8000, 0, "B")],
                       [road(10, along(0, 1000, 100)), road(11, along(7000, 8000, 100))])
        self.assertEqual(m["M"], matcher.Station(60.0, []))
        self.assertEqual(m["A"].near, (None, ("B", 8000)))
        self.assertEqual(m["B"].near, (("A", 8000), None))

    def test_a_gap_of_the_nodes_breaks_the_chain(self):
        m = self.match([(0, 0, "A"), (1000, 0, "B"), (7000, 0, "C"), (8000, 0, "D")],
                       [road(10, along(0, 1000, 100)), road(11, along(7000, 8000, 100))])
        self.assertEqual(m["B"].near, (("A", 1000), None))
        self.assertEqual(m["C"].near, (None, ("D", 1000)))

    def test_an_id_on_two_nodes_is_one_station_at_the_first(self):
        m = self.match([(0, 0, "A"), (500, 0, "B"), (1000, 0, "A"), (1500, 0, "C")], [road(10, along(0, 1500, 100))])
        self.assertEqual(m["A"].near, (None, ("B", 500)))
        self.assertEqual(m["B"].near, (("A", 500), ("C", 1000)))
        self.assertEqual(m["C"].near, (("B", 1000), None))

    def test_json_round_trip(self):
        m = self.match([(0, 0, "A"), (600, 0, "B"), (1500, 0, "C", "Entrance")], [road(10, along(0, 600, 100))])
        text = matcher.to_json(m)
        self.assertIn('"A":{"limit_mph":60.0,"runs":[[10,0,3,false]],"near":[null,["B",600]]}', text)
        self.assertIn('"C":{"limit_mph":60.0,"runs":[]}', text)
        self.assertEqual(matcher.from_json(text), m)

    def test_a_file_without_near_loads_and_is_written_as_it_was(self):
        text = '{"stations":{"S1":{"limit_mph":60.0,"runs":[[10,0,2,false],[12,5,1,true]]},' \
               '"S2":{"limit_mph":55.0,"runs":[]}}}'
        m = matcher.from_json(text)
        self.assertEqual(m, {"S1": matcher.Station(60.0, [(10, 0, 2, False), (12, 5, 1, True)]),
                             "S2": matcher.Station(55.0, [])})
        self.assertIsNone(m["S1"].near)
        self.assertEqual(matcher.to_json(m), text)


def match_file(near_json, more=""):
    return '{"stations":{"S1":{"limit_mph":60.0,"runs":[[10,0,2,false]],"near":%s}%s}}' % (near_json, more)


class NearFromJsonTest(unittest.TestCase):
    """"near" is not needed to publish what is measured: one that is not what to_json() writes is read as none."""

    BROKEN = {
        "an entry without metres": '[["S41"],null]',
        "an empty entry": '[[],null]',
        "an entry of three": '[["S41",5,6],null]',
        "a string": '"S41"',
        "a string of two characters": '"ab"',
        "a number": '7',
        "an object": '{"up":["S41",5]}',
        "one entry": '[["S41",5]]',
        "three entries": '[["S41",5],null,null]',
        "no entries": '[]',
        "metres beyond a float": '[["S41",1e400],null]',
        "metres that are not a number": '[["S41","5"],null]',
        "metres that are true": '[["S41",true],null]',
        "metres that are null": '[null,["S41",null]]',
        "negative metres": '[null,["S41",-1]]',
        "an id that is not a string": '[[41,5],null]',
        "an empty id": '[["",5],null]',
        "an entry that is a string": '["S4",null]',
        "an entry that is a number": '[null,5]',
    }

    def test_a_near_that_is_not_one_is_read_as_none(self):
        for case, near in self.BROKEN.items():
            with self.subTest(case=case):
                with self.assertLogs(matcher.log, "WARNING") as logs:
                    m = matcher.from_json(match_file(near))
                self.assertEqual(m, {"S1": matcher.Station(60.0, [(10, 0, 2, False)])})
                self.assertEqual(len(logs.output), 1)

    def test_one_warning_for_a_file_and_the_other_stations_keep_theirs(self):
        more = ',"S2":{"limit_mph":60.0,"runs":[[10,2,2,false]],"near":[["S1",500],["S3",0]]}' \
               ',"S3":{"limit_mph":60.0,"runs":[[10,4,2,false]],"near":[["S2"],null]}'
        with self.assertLogs(matcher.log, "WARNING") as logs:
            m = matcher.from_json(match_file('[null,["S2",-500]]', more))
        self.assertEqual(logs.output, ['WARNING:traffic_server.matcher:The "near" of 2 stations is not one and is '
                                       'read as none: S1, S3'])
        self.assertEqual([m[s].near for s in ("S1", "S2", "S3")], [None, (("S1", 500), ("S3", 0)), None])

    def test_what_is_written_is_read_without_a_word(self):
        with self.assertNoLogs(matcher.log, "WARNING"):
            m = matcher.from_json(match_file('[null,["S2",585.4]]') )
            self.assertEqual(m["S1"].near, (None, ("S2", 585)))
            self.assertEqual(matcher.from_json(match_file('[null,null]'))["S1"].near, (None, None))
            self.assertIsNone(matcher.from_json(match_file('null'))["S1"].near)


class ReportTest(unittest.TestCase):
    def test_report(self):
        other = corridor("I-394 CD", "WB", [(0, 5000, "X"), (1000, 5000, "Y", "Entrance"), (2000, 5000)])
        nodes = list(NB.nodes) + [mndot.Node("off", "Station", "OFF", 44.95, -93.25, 60.0, False)]
        corridors = [mndot.Corridor("I-35W", "NB", nodes), other]
        m = matcher.match(corridors, [road(10, line(44.90, 44.92, -93.25, 4))], matcher.Params())
        self.assertEqual(
            matcher.report(corridors, m),
            "5 stations, 2 with road segments, 4 road segments\n"
            "Stations without road segments:\n"
            "  I-35W NB: 1 of 3 (S3)\n"
            "  I-394 CD WB: 2 of 2 (X, Y)",
        )

    def test_report_does_not_list_many_stations(self):
        far = corridor("I-94", "WB", [(x, 0, f"F{x}") for x in range(0, 6000, 1000)])
        self.assertEqual(
            matcher.report([far], matcher.match([far], [], matcher.Params())),
            "6 stations, 0 with road segments, 0 road segments\nStations without road segments:\n  I-94 WB: 6 of 6",
        )

    def test_report_of_a_full_match(self):
        m = matcher.match([NB], [road(10, line(44.90, 44.94, -93.25, 8))], matcher.Params())
        self.assertEqual(matcher.report([NB], m), "3 stations, 3 with road segments, 8 road segments")


if __name__ == "__main__":
    unittest.main()
