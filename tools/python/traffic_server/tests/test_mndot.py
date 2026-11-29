import io
import os
import unittest

from traffic_server import mndot

CONFIG = b"""<?xml version='1.0' encoding='UTF-8'?>
<!DOCTYPE tms_config [
<!ELEMENT tms_config (corridor)*>
<!ATTLIST r_node n_type CDATA 'Station'>
<!ATTLIST r_node s_limit CDATA '55'>
<!ATTLIST r_node active CDATA 't'>
]>
<tms_config time_stamp='Thu Nov 26 20:00:04 CST 2026'>
<corridor route='I-35W' dir='NB'>
  <r_node name='rnd_1' station_id='S1' lon='-93.25' lat='44.90' s_limit='60'><detector name='1'/></r_node>
  <r_node name='rnd_2' n_type='Entrance' lon='-93.2501' lat='44.905'/>
  <r_node name='rnd_3' lon='-93.25' lat='44.91'/>
  <r_node name='rnd_4' station_id='S2' lon='-93.25' lat='44.92' active='f'/>
  <r_node name='rnd_5' station_id='S3' lon='bad' lat='44.93'/>
</corridor>
<corridor route='' dir=''></corridor>
</tms_config>
"""

SAMPLES = b"""<?xml version='1.0' encoding='UTF-8'?>
<!DOCTYPE traffic_sample [
<!ATTLIST sample speed CDATA 'UNKNOWN'>
]>
<traffic_sample time_stamp='Fri Nov 27 13:04:30 CST 2026' period='30'>
	<sample sensor='S1' flow='870' speed='59' occ='6.83'/>
	<sample sensor='S2' flow='0' occ='0'/>
	<sample sensor='S3' flow='10' speed='UNKNOWN'/>
	<sample sensor='S4' flow='10' speed='-3'/>
	<sample sensor='S5' flow='10' speed='nan'/>
	<sample sensor='S6' flow='10' speed='0'/>
</traffic_sample>
"""


class MndotTest(unittest.TestCase):
    def test_config(self):
        corridors = mndot.parse_config(io.BytesIO(CONFIG))
        self.assertEqual(len(corridors), 1)
        c = corridors[0]
        self.assertEqual((c.route, c.direction), ("I-35W", "NB"))
        # The node without coordinates is left out.
        self.assertEqual([n.name for n in c.nodes], ["rnd_1", "rnd_2", "rnd_3", "rnd_4"])
        self.assertEqual(c.nodes[0], mndot.Node("rnd_1", "Station", "S1", 44.90, -93.25, 60.0, True))
        self.assertEqual(c.nodes[1].node_type, "Entrance")
        self.assertEqual(c.nodes[2].station_id, None)
        self.assertEqual(c.nodes[2].limit_mph, 55.0)
        self.assertFalse(c.nodes[3].active)

    def test_samples(self):
        timestamp, period, speeds = mndot.parse_samples(io.BytesIO(SAMPLES))
        self.assertEqual(period, 30)
        # 13:04:30 CST is 19:04:30 UTC.
        self.assertEqual(timestamp, 1795806270)
        self.assertEqual(speeds, {"S1": 59.0, "S6": 0.0})

    def test_timestamp_in_summer_time(self):
        self.assertEqual(mndot.parse_timestamp("Mon Jul 6 08:00:00 CDT 2026"), 1783342800)
        with self.assertRaises(ValueError):
            mndot.parse_timestamp("Mon Jul 6 08:00:00 PST 2026")

    def test_timestamp_out_of_range(self):
        # calendar.timegm takes day 99 for a day of a later month, and fails with OverflowError for a huge year.
        for s in (
            "Fri Nov 99 13:04:30 CST 2026",
            "Fri Nov 0 13:04:30 CST 2026",
            "Fri Feb 30 13:04:30 CST 2026",
            "Fri Nov 27 25:04:30 CST 2026",
            "Fri Nov 27 13:60:30 CST 2026",
            "Fri Nov 27 13:04:61 CST 2026",
            "Fri Nov 27 -1:04:30 CST 2026",
            "Fri Nov 27 13:04:30 CST 99999999999999999999",
            "Fri Nov 27 13:04:30 CST 292277026596",
            "Fri Nov 27 13:04:30 CST 9999",
            "Fri Nov 27 13:04:30 CST 1",
            "Fri Nov 27 13:04:30 CST -2026",
            "Fri Nov 27 13:04:30 CST",
            "",
        ):
            with self.subTest(s), self.assertRaises(ValueError):
                mndot.parse_timestamp(s)
        with self.assertRaises(ValueError):
            mndot.parse_samples(io.BytesIO(SAMPLES.replace(b"Nov 27", b"Nov 99")))

    def test_samples_are_read_without_a_tree(self):
        # The largest feed the publisher reads, of the smallest elements: a tree of them took 180 MiB.
        import tracemalloc
        from traffic_server import sources

        head = b"<traffic_sample time_stamp='Fri Nov 27 13:04:30 CST 2026' period='30'><sample sensor='S1' speed='5'/>"
        body = head + b"<a/>" * ((sources.SAMPLES_MAX_INFLATED - len(head)) // 4 - 5) + b"</traffic_sample>"
        tracemalloc.start()
        try:
            got = mndot.parse_samples(io.BytesIO(body))
            peak = tracemalloc.get_traced_memory()[1]
        finally:
            tracemalloc.stop()
        self.assertEqual(got, (1795806270, 30, {"S1": 5.0}))
        self.assertLess(peak, 1 << 20)

    def test_samples_parse_errors_come_first(self):
        # As with a tree: what is not XML is "Not XML", wherever the mistake is.
        with self.assertRaisesRegex(ValueError, "^Not XML"):
            mndot.parse_samples(io.BytesIO(SAMPLES.replace(b"Nov 27", b"Nov 99") + b"<junk>"))
        with self.assertRaisesRegex(ValueError, "^Expected <traffic_sample>"):
            mndot.parse_samples(io.BytesIO(b"<html><sample sensor='S1' speed='5'/></html>"))

    def test_samples_refuse_an_external_entity(self):
        # As ElementTree did: an external entity is never read, and a reference to one is an error, in an attribute
        # or in content.
        head = b'<?xml version="1.0"?>\n<!DOCTYPE t [<!ENTITY e SYSTEM "file:///etc/passwd">]>'
        root = b'<traffic_sample time_stamp="Fri Nov 27 13:05:00 CST 2026" period="30">'
        for body in (b'<sample sensor="&e;" speed="1"/>', b'&e;<sample sensor="a" speed="1"/>'):
            with self.subTest(body=body), self.assertRaisesRegex(ValueError, "^Not XML"):
                mndot.parse_samples(io.BytesIO(head + root + body + b"</traffic_sample>"))

    def test_not_a_feed(self):
        with self.assertRaises(ValueError):
            mndot.parse_samples(io.BytesIO(b"<html>Service unavailable</html>"))
        with self.assertRaises(ValueError):
            mndot.parse_samples(io.BytesIO(b"\x1f\x8b not xml"))
        with self.assertRaises(ValueError):
            mndot.parse_config(io.BytesIO(SAMPLES))


def _incident_feed(*incidents: str) -> io.BytesIO:
    body = "".join(incidents)
    return io.BytesIO(
        f"<?xml version='1.0' encoding='UTF-8'?>\n<active_incidents time_stamp='Sun Nov 29 13:36:07 CST 2026'>"
        f"{body}</active_incidents>".encode()
    )


def _inc(**attrs: str) -> str:
    a = dict(
        name="L1",
        event_type="INCIDENT_CRASH",
        event_date="Sun Nov 29 12:55:23 CST 2026",
        lane_code="Mainline",
        road="I-94",
        dir="WB",
        lon="-93.5",
        lat="45.2",
        impact="....",
        cleared="false",
    )
    a.update(attrs)
    return "<incident " + " ".join(f"{k}='{v}'" for k, v in a.items() if v is not None) + "/>"


class IncidentsTest(unittest.TestCase):
    def test_live_sample(self):
        # data/incident.xml is incident.xml.gz of the feed as it was on 2026-11-29 (it has a DTD).
        with open(os.path.join(os.path.dirname(__file__), "data", "incident.xml"), "rb") as f:
            timestamp, incidents = mndot.parse_incidents(f)
        # 13:36:07 CST is 19:36:07 UTC.
        self.assertEqual(timestamp, 1795980967)
        self.assertEqual(len(incidents), 8)
        self.assertEqual(
            incidents[2],
            mndot.Incident(
                name="L004_15889827",
                kind=3,
                reported=1795980883,
                detail="Debris",
                lane_code="Mainline",
                road="I-94",
                heading="WB",
                location="Dale St",
                lat=44.9518,
                lon=-93.12632,
                lanes=(0, 0, 0, 0),
                confirmed=False,
            ),
        )
        self.assertEqual(incidents[3].kind, 0)
        self.assertEqual(incidents[3].detail, "")
        self.assertEqual(incidents[5].kind, 1)
        self.assertEqual(incidents[5].location, "Dale St")

    def test_roadwork(self):
        # The live feed had no roadwork when the sample was taken; this one is made up from its attributes.
        _, incidents = mndot.parse_incidents(_incident_feed(_inc(event_type="INCIDENT_ROADWORK", confirmed="true")))
        self.assertEqual([(i.kind, i.confirmed) for i in incidents], [(2, True)])

    def test_kinds(self):
        kinds = ("CRASH", "STALL", "ROADWORK", "HAZARD")
        feed = _incident_feed(*(_inc(name=k, event_type="INCIDENT_" + k) for k in kinds))
        self.assertEqual([i.kind for i in mndot.parse_incidents(feed)[1]], [0, 1, 2, 3])

    def test_left_out(self):
        feed = _incident_feed(
            _inc(name="ok"),
            _inc(name="cleared", cleared="true"),
            _inc(name="other", event_type="INCIDENT_WEATHER"),
            _inc(name="nolat", lat=None),
            _inc(name="badlon", lon="abc"),
            _inc(name="nanlat", lat="nan"),
            _inc(name="far", lat="91"),
            _inc(name="farlon", lon="-181"),
            _inc(name="nodate", event_date="yesterday"),
            _inc(name="notype", event_type=None),
            _inc(name=""),
            _inc(name=None),
        )
        self.assertEqual([i.name for i in mndot.parse_incidents(feed)[1]], ["ok"])

    def test_missing_optional_attributes(self):
        _, incidents = mndot.parse_incidents(_incident_feed(_inc(lane_code=None, road=None, dir=None, impact=None)))
        i = incidents[0]
        self.assertEqual(
            (i.detail, i.lane_code, i.road, i.heading, i.location, i.lanes, i.confirmed), ("",) * 5 + ((), False)
        )

    def test_impact(self):
        # IRIS LaneImpact.java: '.' free flowing, '?' affected, '!' blocked; one character per lane with a
        # shoulder on each side. Anything else is free flowing, as in LaneImpact.fromString.
        for impact, lanes in (
            ("......", (0, 0, 0, 0)),
            (".?!.", (1, 2)),
            ("!?!!?!", (1, 2, 2, 1)),
            (".x ?!.", (0, 0, 1, 2)),
            ("!!", ()),
            (".", ()),
            ("", ()),
            ("." + "!" * 20 + ".", (2,) * 20),
        ):
            with self.subTest(impact):
                _, incidents = mndot.parse_incidents(_incident_feed(_inc(impact=impact)))
                self.assertEqual(incidents[0].lanes, lanes)

    def test_not_an_incident_feed(self):
        for data in (b"<html>Service unavailable</html>", b"\x1f\x8b not xml", b"", SAMPLES, b"<active_incidents"):
            with self.subTest(data[:20]), self.assertRaises(ValueError):
                mndot.parse_incidents(io.BytesIO(data))
        with self.assertRaises(ValueError):
            mndot.parse_incidents(io.BytesIO(_incident_feed().getvalue().replace(b"Nov 29", b"Nov 99")))
        with self.assertRaises(ValueError):
            mndot.parse_incidents(io.BytesIO(_incident_feed().getvalue().replace(b" time_stamp", b" x")))


if __name__ == "__main__":
    unittest.main()
