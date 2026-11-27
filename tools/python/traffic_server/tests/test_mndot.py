import io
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

    def test_not_a_feed(self):
        with self.assertRaises(ValueError):
            mndot.parse_samples(io.BytesIO(b"<html>Service unavailable</html>"))
        with self.assertRaises(ValueError):
            mndot.parse_samples(io.BytesIO(b"\x1f\x8b not xml"))
        with self.assertRaises(ValueError):
            mndot.parse_config(io.BytesIO(SAMPLES))


if __name__ == "__main__":
    unittest.main()
