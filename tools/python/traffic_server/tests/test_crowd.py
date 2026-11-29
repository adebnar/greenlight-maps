import calendar
import json
import unittest
from unittest import mock

from traffic_server import crowd, traffic_format
from traffic_server.roads_index import RoadIndex
from traffic_server.traffic_format import G0, G1, G2, G3, G4, G5, Run

R = "US_Minnesota_Minneapolis"
V = 261110
T0 = 1795881600  # 16:00 UTC
TRUNK, MOTORWAY, ONEWAY, LONG = 1, 2, 3, 4
INDEX = RoadIndex(
    {TRUNK: (20, False, False), MOTORWAY: (20, True, True), ONEWAY: (20, True, False), LONG: (32768, True, True)}
)
EXAMPLE = b'{"r": "US_Minnesota_Minneapolis", "v": 261110, "f": 48213, "a": 4, "b": 9, "d": 0, "g": 1, "t": 1795881600}'


def roads(version, region):
    return INDEX if (version, region) == (V, R) else None


def zeros(n):
    return b"\0" * n


def report(fid=MOTORWAY, first=0, last=4, reverse=False, group=G1, time=T0, region=R, version=V):
    return crowd.Report(region, version, fid, first, last, reverse, group, time)


def runs(agg, now):
    return agg.state(now)["regions"].get(f"{V}/{R}", [])


class ParseReportTest(unittest.TestCase):
    def body(self, **changes):
        doc = json.loads(EXAMPLE)
        doc.update(changes)
        return json.dumps(doc).encode()

    def test_example(self):
        self.assertEqual(crowd.parse_report(EXAMPLE), crowd.Report(R, V, 48213, 4, 9, False, 1, 1795881600))

    def test_reverse(self):
        self.assertTrue(crowd.parse_report(self.body(d=1)).reverse)

    def test_rejected(self):
        doc = json.loads(EXAMPLE)
        missing = dict(doc)
        del missing["t"]
        bodies = [
            self.body(x=1),
            json.dumps(missing).encode(),
            self.body(g=6),
            self.body(a=5, b=4),
            self.body(v=True),
            self.body(f=1.0),
            self.body(r="US/Minnesota"),
            self.body(r=".."),
            self.body(r=""),
            self.body(r="x" * 65),
            self.body(v=99999),
            self.body(b=32768),
            self.body(d=2),
            self.body(t=-1),
            self.body(f=1 << 32),
            b"[1, 2]",
            b"\xff\xfe",
            b"not json",
            b'{"r": "a", "r": "b", "v": 261110, "f": 1, "a": 0, "b": 0, "d": 0, "g": 1, "t": 0}',
            EXAMPLE + b" " * crowd.MAX_BODY,
        ]
        for body in bodies:
            with self.subTest(body=body[:80]):
                self.assertIsNone(crowd.parse_report(body))


class AggregatorTest(unittest.TestCase):
    def setUp(self):
        self.agg = crowd.Aggregator(roads, random_bytes=zeros)

    def send(self, senders, now=T0, **kw):
        return [self.agg.add(s, report(**kw), now) for s in senders]

    def test_three_senders_make_a_jam(self):
        self.assertEqual(self.send(["a", "b"]), [204, 204])
        self.assertEqual(runs(self.agg, T0), [])
        self.send(["c"])
        state = self.agg.state(T0)
        self.assertEqual(state, {"version": 1, "made": T0, "regions": {f"{V}/{R}": [[MOTORWAY, 0, 5, 0, G1]]}})

    def test_same_sender_three_times(self):
        self.send(["a", "a", "a"])
        self.assertEqual(runs(self.agg, T0), [])

    def test_overlap_of_ranges(self):
        for sender, (first, last) in zip("abc", [(0, 5), (3, 9), (4, 7)]):
            self.agg.add(sender, report(first=first, last=last), T0)
        self.assertEqual(runs(self.agg, T0), [[MOTORWAY, 4, 2, 0, G1]])

    def test_median_on_motorway(self):
        for groups, expected in [((G1, G1, G3), G1), ((G0, G2, G3), G2)]:
            agg = crowd.Aggregator(roads, random_bytes=zeros)
            for sender, group in zip("abc", groups):
                agg.add(sender, report(group=group), T0)
            self.assertEqual(runs(agg, T0), [[MOTORWAY, 0, 5, 0, expected]])

    def test_trunk_road(self):
        self.send("abc", fid=TRUNK, group=G2)
        self.assertEqual(runs(self.agg, T0), [])
        self.send("abc", fid=TRUNK, group=G1)
        self.assertEqual(runs(self.agg, T0), [[TRUNK, 0, 5, 0, G1]])
        agg = crowd.Aggregator(roads, random_bytes=zeros)
        for sender, group, now in zip("abcd", [G1, G1, G3, G3], [T0, T0, T0 + 1, T0 + 2]):
            agg.add(sender, report(fid=TRUNK, group=group), now)
        self.assertEqual(runs(agg, T0 + 2), [])  # two senders of a jam; G3 says nothing on a trunk road

    def test_trunk_g2_and_g3_are_no_evidence(self):
        self.assertEqual(self.send("abc", fid=TRUNK, group=G2), [204] * 3)
        self.assertEqual(len(self.agg._evidence), 0)
        self.assertEqual(runs(self.agg, T0), [])
        self.send("abc", fid=TRUNK, group=G1, now=T0 + 1)
        self.send("de", fid=TRUNK, group=G2, now=T0 + 2)
        self.send("f", fid=TRUNK, group=G3, now=T0 + 2)
        self.assertEqual(runs(self.agg, T0 + 2), [[TRUNK, 0, 5, 0, G1]])
        self.send("abc", fid=TRUNK, group=G2, now=T0 + 3)  # keep their G1
        self.assertEqual(runs(self.agg, T0 + 3), [[TRUNK, 0, 5, 0, G1]])
        self.assertEqual({group for _, group in self.agg._evidence.values()}, {G1})
        self.send("de", fid=TRUNK, group=G4, now=T0 + 4)
        self.assertEqual(runs(self.agg, T0 + 4), [])

    def test_trunk_g2_counts_towards_the_rate_limit(self):
        for _ in range(crowd.RATE_LIMIT):
            self.assertEqual(self.agg.add("a", report(fid=TRUNK, group=G2), T0), 204)
        self.assertEqual(self.agg.add("a", report(fid=TRUNK, group=G1), T0), 429)

    def test_directions_are_apart(self):
        self.send("abc", fid=TRUNK, reverse=True, first=2, last=3)
        self.send("abc", fid=TRUNK, first=0, last=1, group=G0)
        self.assertEqual(runs(self.agg, T0), [[TRUNK, 0, 2, 0, G0], [TRUNK, 2, 2, 1, G1]])

    def test_groups_split_runs(self):
        self.send("abc", first=0, last=1, group=G1)
        self.send("abc", first=2, last=3, group=G3)
        self.send("abc", first=5, last=5, group=G3)
        expected = [[MOTORWAY, 0, 2, 0, G1], [MOTORWAY, 2, 2, 0, G3], [MOTORWAY, 5, 1, 0, G3]]
        self.assertEqual(runs(self.agg, T0), expected)

    def test_clearing(self):
        self.send("abc", group=G1)
        self.send("abc", now=T0 + 1, group=G5)
        self.assertEqual(runs(self.agg, T0 + 1), [])
        agg = crowd.Aggregator(roads, random_bytes=zeros)
        for sender in "abc":
            agg.add(sender, report(group=G1), T0)
        agg.add("d", report(group=G5), T0 + 1)
        self.assertEqual(runs(agg, T0 + 1), [[MOTORWAY, 0, 5, 0, G1]])
        agg.add("e", report(group=G5), T0 + 2)
        self.assertEqual(runs(agg, T0 + 2), [])

    def test_two_jams_and_one_free_are_no_jam(self):
        self.send("ab", group=G0)
        self.send("c", group=G5, now=T0 + 1)
        self.assertEqual(runs(self.agg, T0 + 1), [])
        self.send("d", group=G0, now=T0 + 2)
        self.assertEqual(runs(self.agg, T0 + 2), [[MOTORWAY, 0, 5, 0, G0]])

    def test_same_senders_change_their_value(self):
        self.send("abc", group=G1)
        self.assertEqual(runs(self.agg, T0), [[MOTORWAY, 0, 5, 0, G1]])
        self.send("abc", group=G5, now=T0 + 60)
        self.assertEqual(runs(self.agg, T0 + 60), [])

    def test_new_free_senders_clear(self):
        self.send("abc", group=G1)
        self.send("d", group=G5, now=T0 + 60)
        self.assertEqual(runs(self.agg, T0 + 60), [[MOTORWAY, 0, 5, 0, G1]])
        self.send("e", group=G5, now=T0 + 120)
        self.assertEqual(runs(self.agg, T0 + 120), [])

    def test_a_repeat_keeps_the_place_and_lifetime(self):
        self.send("a", group=G1)
        self.send("bc", group=G1, now=T0 + 100)
        self.send("a", group=G1, now=T0 + 800, time=T0 + 600)  # its entry still dates from T0
        self.assertEqual(runs(self.agg, T0 + 900), [[MOTORWAY, 0, 5, 0, G1]])
        self.assertEqual(runs(self.agg, T0 + 901), [])
        self.send("a", group=G1, now=T0 + 902, time=T0 + 900)  # a new entry
        self.assertEqual(runs(self.agg, T0 + 902), [[MOTORWAY, 0, 5, 0, G1]])
        self.assertEqual(runs(self.agg, T0 + 1001), [])  # b and c are gone
        self.assertEqual([len(v) for v in self.agg._sender_evidence.values()], [5])

    def jams_over_time(self, persistent, persistent_group, stream_group, minutes, start=None):
        """States once a minute while |persistent| senders repeat |persistent_group| every 5 seconds and a new
        sender reports |stream_group| every 30 seconds, from 15 s on; whether each state had the jam."""
        shown = []
        for second in range(0, minutes * 60, 5):
            now = T0 + second
            t = now - now % 300  # as the phone rounds it
            for sender in persistent:
                self.agg.add(sender, report(group=persistent_group, time=t), now)
            if second % 30 == 15:
                self.agg.add(f"new{second}", report(group=stream_group, time=t), now)
            if second % 60 == 55:
                shown.append(bool(runs(self.agg, now)))
        return shown

    def test_two_persistent_free_senders_do_not_outvote_new_jam_senders(self):
        shown = self.jams_over_time(["p", "q"], G5, G1, 40)
        self.assertEqual(shown, [False] + [True] * 39)  # from the third new sender on, also after p and q lapse

    def test_two_persistent_jam_senders_do_not_hold_a_jam(self):
        self.send("pqr", group=G0)
        self.assertEqual(runs(self.agg, T0), [[MOTORWAY, 0, 5, 0, G0]])
        shown = self.jams_over_time(["p", "q"], G0, G5, 40)
        self.assertEqual(shown, [False] * 40)

    def test_expiry(self):
        self.send("abc")
        self.assertEqual(runs(self.agg, T0 + 899), [[MOTORWAY, 0, 5, 0, G1]])
        self.assertEqual(runs(self.agg, T0 + 901), [])
        self.assertEqual(len(self.agg._evidence), 0)

    def test_unused_reports(self):
        unusable = [
            report(region="US_Minnesota_Duluth"),
            report(version=V + 1),
            report(fid=99),
            report(last=20),
            report(fid=ONEWAY, reverse=True),
            report(fid=MOTORWAY, reverse=True),
            report(time=T0 - 421),
            report(time=T0 + 301),
        ]
        for rep in unusable:
            with self.subTest(rep=rep):
                for sender in "abc":
                    self.assertEqual(self.agg.add(sender, rep, T0), 204)
                self.assertEqual(self.agg.state(T0)["regions"], {})

    def test_time_window_edges_are_used(self):
        self.assertEqual(crowd.MAX_PAST_S, 420)  # rounded down to 300 s and sent within a minute: at most 360 s old
        self.send("abc", time=T0 - 420)
        self.send("abc", time=T0 + 300, fid=TRUNK, group=G0)
        self.assertEqual(len(self.agg.state(T0)["regions"][f"{V}/{R}"]), 2)
        self.send("def", time=T0 - 421, first=10, last=12)
        self.assertEqual(len(self.agg._evidence), 30)

    def test_rate_limit(self):
        for i in range(60):
            self.assertEqual(self.agg.add("a", report(fid=99), T0 + i), 204)
        self.assertEqual(self.agg.add("a", report(group=G1), T0 + 100), 429)
        self.send("bc", now=T0 + 100)
        self.assertEqual(runs(self.agg, T0 + 100), [])  # the 429 report was not used
        self.assertEqual(self.agg.add("b", report(), T0 + 100), 204)
        self.assertEqual(self.agg.add("a", report(), T0 + 300), 204)
        self.assertEqual(runs(self.agg, T0 + 300), [[MOTORWAY, 0, 5, 0, G1]])

    def test_unused_reports_count_towards_rate_limit(self):
        for _ in range(60):
            self.agg.add("a", report(fid=99), T0)
        self.assertEqual(self.agg.add("a", report(), T0), 429)

    def test_max_senders(self):
        with mock.patch.object(crowd, "MAX_SENDERS", 2):
            self.send("ab")
            self.assertEqual(self.agg.add("c", report(), T0), 204)
            self.assertEqual(runs(self.agg, T0), [])
            self.assertEqual(self.agg.add("c", report(), T0 + 300), 204)
            self.assertEqual(runs(self.agg, T0 + 300), [[MOTORWAY, 0, 5, 0, G1]])

    def test_salt(self):
        before = calendar.timegm((2026, 11, 28, 8, 59, 0))
        after = calendar.timegm((2026, 11, 28, 9, 0, 30))
        salts = iter([b"\1" * 16, b"\2" * 16])
        agg = crowd.Aggregator(roads, random_bytes=lambda n: next(salts))
        for sender in "abc":
            for _ in range(60):
                agg.add(sender, report(time=before - 59), before)
        self.assertEqual(runs(agg, before), [[MOTORWAY, 0, 5, 0, G1]])
        self.assertEqual(runs(agg, after), [])
        for sender in "ab":
            self.assertEqual(agg.add(sender, report(time=before - 59), after), 204)
        self.assertEqual(runs(agg, after), [])  # the evidence of before is gone: two senders, not five
        self.assertEqual(agg.add("c", report(time=before - 59), after), 204)
        self.assertEqual(runs(agg, after), [[MOTORWAY, 0, 5, 0, G1]])
        self.assertEqual(len(agg._evidence), 15)
        # the clock going back does not change the salt, nor crash
        self.assertEqual(runs(agg, before), [[MOTORWAY, 0, 5, 0, G1]])
        self.assertEqual(runs(agg, after + 86400 - 60), [])

    def test_no_address_stored(self):
        self.agg.add("192.0.2.7", report(), T0)
        self.assertNotIn("192.0.2.7", repr(vars(self.agg)))

    def test_max_evidence(self):
        with mock.patch.object(crowd, "MAX_EVIDENCE", 10):
            self.assertEqual(self.agg.add("a", report(first=0, last=9), T0), 204)
            self.agg.add("a", report(first=0, last=9, group=G0), T0 + 1)  # replacing is not new evidence
            self.assertEqual(len(self.agg._evidence), 10)
            # A full table: the sender with the most gives up its oldest entries, segments 0 and 1 of a.
            self.assertEqual(self.send("bc", first=9, last=9, now=T0 + 2), [204, 204])
            self.assertEqual(len(self.agg._evidence), 10)
            self.assertEqual(runs(self.agg, T0 + 2), [[MOTORWAY, 9, 1, 0, G1]])
            self.assertEqual(sorted(len(v) for v in self.agg._sender_evidence.values()), [1, 1, 8])

    def test_a_full_table_takes_from_a_sender_with_k_entries_only_when_all_others_have_fewer(self):
        """docs/TRAFFIC_REPORTS.md, "Known limits": n addresses take an entry of a sender holding k only once n (k - 1)
        + k entries fill the table; of senders with as many, the last to reach that many gives way."""
        def held(name):
            return len(self.agg._sender_evidence.get(crowd.hashlib.sha256(zeros(16) + name.encode()).digest()[:16], []))
        with mock.patch.object(crowd, "MAX_EVIDENCE", 12):
            self.agg.add("a", report(first=0, last=3), T0)
            self.agg.add("b", report(first=4, last=7, group=G5), T0 + 1)
            self.agg.add("c", report(first=8, last=11, group=G5), T0 + 2)
            for segment in (12, 13):  # c and then b give up an entry: each was the last to reach 4
                self.agg.add("d", report(first=segment, last=segment, group=G5), T0 + 3)
            self.assertEqual([held(name) for name in "abcd"], [4, 3, 3, 2])
            self.agg.add("d", report(first=14, last=14, group=G5), T0 + 4)  # 3 (4 - 1) + 4 = 13 > 12
            self.assertEqual([held(name) for name in "abcd"], [3, 3, 3, 3])
            self.assertEqual(sorted(segment[4] for segment, _ in self.agg._evidence if segment[4] < 4), [1, 2, 3])

    def test_flood_does_not_starve_others(self):
        for sender in range(7):
            self.assertEqual(self.agg.add(f"f{sender}", report(fid=LONG, first=0, last=32767, group=G5), T0), 204)
        self.assertEqual(len(self.agg._evidence), 0)
        for sender in range(7):
            for i in range(59):
                self.agg.add(f"f{sender}", report(fid=LONG, first=i * 350, last=i * 350 + 349, group=G5), T0)
        self.assertEqual(len(self.agg._evidence), 7 * crowd.MAX_SENDER_EVIDENCE)
        self.send("abc")
        self.assertEqual(runs(self.agg, T0), [[MOTORWAY, 0, 5, 0, G1]])

    def test_the_caps_are_twice_what_a_phone_can_reach(self):
        # docs/TRAFFIC_REPORTS.md, "Caps": 175 segments in the densest 2,700 m of a road, 778 segments in 15 minutes.
        self.assertEqual((crowd.MAX_REPORT_SEGMENTS, crowd.MAX_SENDER_EVIDENCE, crowd.MAX_SEGMENT_SENDERS),
                         (350, 1600, 16))

    def test_a_segment_keeps_16_senders_with_the_three_newest(self):
        def held(name):
            return crowd.hashlib.sha256(zeros(16) + name.encode()).digest()[:16] in self.agg._sender_evidence

        for i in range(20):
            self.agg.add(f"old{i}", report(group=G5), T0 + i)
        self.assertEqual(len(self.agg._evidence), 5 * crowd.MAX_SEGMENT_SENDERS)
        # The oldest stay: pushed out, a repeating sender would come back as the newest.
        self.assertEqual([i for i in range(20) if held(f"old{i}")], list(range(12)) + [16, 17, 18, 19])
        self.send("abc", now=T0 + 30)
        self.assertEqual(runs(self.agg, T0 + 30), [[MOTORWAY, 0, 5, 0, G1]])
        self.assertEqual(len(self.agg._evidence), 5 * crowd.MAX_SEGMENT_SENDERS)
        self.send("de", now=T0 + 40, group=G5)
        self.assertEqual(runs(self.agg, T0 + 40), [])

    def test_a_flood_from_100_addresses_does_not_lock_out_honest_senders(self):
        flood = 100 * crowd.MAX_SENDER_EVIDENCE
        with mock.patch.object(crowd, "MAX_EVIDENCE", flood):
            for sender in range(100):
                for i in range(-(-crowd.MAX_SENDER_EVIDENCE // crowd.MAX_REPORT_SEGMENTS)):
                    first = (sender * 5 + i) * crowd.MAX_REPORT_SEGMENTS % 32000
                    self.agg.add(f"f{sender}", report(fid=LONG, first=first, last=first + crowd.MAX_REPORT_SEGMENTS - 1,
                                                      group=G5), T0)
            self.assertEqual(len(self.agg._evidence), flood)
            self.send("def", now=T0 + 60)
            self.assertEqual(runs(self.agg, T0 + 60), [[MOTORWAY, 0, 5, 0, G1]])
            self.send("abc", now=T0 + 120, group=G5)
            self.assertEqual(runs(self.agg, T0 + 120), [])
            self.assertEqual(len(self.agg._evidence), flood)

    def test_a_flood_neither_flushes_nor_shortens_honest_evidence(self):
        """docs/TRAFFIC_REPORTS.md, "Known limits": n addresses at the rate limit on fresh segments, and one honest
        sender a minute reporting one segment. At 1/50 of the caps, so that an address's share of the full table
        (4,000 / n) is more than the honest sender's entries, as with 200,000 / n at full size and a short report."""
        honest_fid = 5000
        index = RoadIndex({**{fid: (7, False, True) for fid in range(1, 1001)}, honest_fid: (10, False, True)})
        with mock.patch.object(crowd, "MAX_EVIDENCE", 4000), mock.patch.object(crowd, "MAX_SENDER_EVIDENCE", 32), \
                mock.patch.object(crowd, "MAX_REPORT_SEGMENTS", 7):
            for n in (125, 500, 2000):
                with self.subTest(addresses=n):
                    agg = crowd.Aggregator(lambda v, r: index, random_bytes=zeros)
                    fid = 0
                    shown = []
                    for minute in range(17):
                        now = T0 + 60 * minute
                        for address in range(n):
                            for _ in range(crowd.RATE_LIMIT * 60 // crowd.RATE_WINDOW_S):
                                fid = fid % 1000 + 1
                                agg.add(f"10.0.{address >> 8}.{address & 255}", report(fid=fid, first=0, last=6,
                                                                                   group=G5, time=now), now)
                        agg.add(f"honest{minute}", report(fid=honest_fid, first=0, last=0, group=G0, time=now),
                                now + 30)
                        shown.append(any(row[0] == honest_fid for row in runs(agg, now + 59)))
                        # Every honest entry lives its 15 minutes: those of the last 15 minutes are all there.
                        held = sum(1 for (segment, _) in agg._evidence if segment[2] == honest_fid)
                        self.assertEqual(held, min(minute + 1, 15), (n, minute))
                    self.assertEqual(shown, [False, False] + [True] * 15)

    def test_long_report_unused(self):
        self.send("abc", fid=LONG, first=0, last=crowd.MAX_REPORT_SEGMENTS)
        self.assertEqual(len(self.agg._evidence), 0)
        self.send("abc", fid=LONG, first=0, last=crowd.MAX_REPORT_SEGMENTS - 1)
        self.assertEqual(runs(self.agg, T0), [[LONG, 0, crowd.MAX_REPORT_SEGMENTS, 0, G1]])

    def test_sender_cap(self):
        with mock.patch.object(crowd, "MAX_SENDER_EVIDENCE", 10):
            self.agg.add("a", report(first=0, last=9, group=G5), T0)
            self.agg.add("a", report(first=10, last=12, group=G1), T0)  # at the cap: dropped
            self.agg.add("b", report(first=0, last=12, group=G1), T0)
            self.agg.add("c", report(first=0, last=12, group=G1), T0)
            self.assertEqual(runs(self.agg, T0), [])  # two senders of a jam
            self.agg.add("a", report(first=0, last=9, group=G1), T0 + 1)  # refreshing is allowed
            self.assertEqual(runs(self.agg, T0 + 1), [[MOTORWAY, 0, 10, 0, G1]])
            self.assertEqual(sorted(len(v) for v in self.agg._sender_evidence.values()), [10, 10, 10])

    def test_sender_counters_do_not_leak(self):
        self.send("abc")
        self.agg.add("d", report(time=T0 + 600), T0 + 600)
        self.agg.state(T0 + 901)
        self.assertEqual([len(v) for v in self.agg._sender_evidence.values()], [5])
        self.agg.add("e", report(time=T0 + 900), T0 + 1000)  # head expiry in add
        self.assertEqual([len(v) for v in self.agg._sender_evidence.values()], [5, 5])
        self.agg.state(T0 + 2000)
        self.assertEqual(self.agg._sender_evidence, {})
        self.send("abc", now=T0 + 2000, time=T0 + 2000)
        self.agg.state(calendar.timegm((2026, 11, 29, 9, 0, 0)))
        self.assertEqual(self.agg._sender_evidence, {})

    def test_clock_going_back_expires_rate_windows(self):
        for _ in range(61):
            self.agg.add("a", report(fid=99), T0 + 1000)
        self.assertEqual(self.agg.add("a", report(fid=99), T0 + 1000), 429)
        self.assertEqual(self.agg.add("a", report(), T0), 204)
        with mock.patch.object(crowd, "MAX_SENDERS", 3):
            agg = crowd.Aggregator(roads, random_bytes=zeros)
            for sender in "xyz":
                agg.add(sender, report(fid=99), T0 + 1000)
            for sender in "abc":  # x, y and z are purged, though in order of window start they block the head
                self.assertEqual(agg.add(sender, report(), T0), 204)
            self.assertEqual(runs(agg, T0), [[MOTORWAY, 0, 5, 0, G1]])

    def test_totals(self):
        empty = {"taken": 0, "used": 0, "limited": 0, "unknown": 0, "unused": 0, "entries": 0, "senders": 0,
                 "rate_counted": 0}
        self.assertEqual(self.agg.take_totals(), empty)
        self.send("abc")
        self.send("d", region="Nowhere")
        self.send("d", version=V + 1)
        self.send("d", fid=99)
        self.send("d", time=T0 - 1000)
        self.send("d", fid=TRUNK, group=G2)
        for _ in range(crowd.RATE_LIMIT):
            self.agg.add("e", report(fid=99), T0)
        self.assertEqual(self.agg.add("e", report(), T0), 429)
        totals = self.agg.take_totals()
        self.assertEqual(totals, {"taken": 3 + 5 + crowd.RATE_LIMIT + 1, "used": 3, "limited": 1, "unknown": 2,
                                  "unused": 3 + crowd.RATE_LIMIT, "entries": 15, "senders": 3, "rate_counted": 5})
        self.assertEqual(self.agg.take_totals(), dict(empty, entries=15, senders=3, rate_counted=5))
        self.agg.state(T0 + 901)
        self.assertEqual(self.agg.take_totals(), dict(empty, rate_counted=5))
        self.assertTrue(all(type(v) is int for v in totals.values()))


class ParseStateTest(unittest.TestCase):
    def test_round_trip(self):
        agg = crowd.Aggregator(roads, random_bytes=zeros)
        for sender in "abc":
            agg.add(sender, report(first=0, last=1, group=G1), T0)
            agg.add(sender, report(fid=TRUNK, first=3, last=3, reverse=True, group=G0), T0)
        made, result = crowd.parse_state(json.dumps(agg.state(T0 + 5)).encode())
        self.assertEqual(made, T0 + 5)
        self.assertEqual(result, {(V, R): [Run(TRUNK, 3, 1, True, G0, True), Run(MOTORWAY, 0, 2, False, G1, True)]})

    def test_empty(self):
        agg = crowd.Aggregator(roads, random_bytes=zeros)
        self.assertEqual(crowd.parse_state(json.dumps(agg.state(T0)).encode()), (T0, {}))

    def test_malformed(self):
        good = {"version": 1, "made": T0, "regions": {f"{V}/{R}": [[1, 0, 2, 0, G1]]}}
        crowd.parse_state(json.dumps(good).encode())

        def bad(**changes):
            doc = dict(good)
            doc.update(changes)
            return json.dumps(doc).encode()

        bodies = [
            b"not json",
            b"\xff",
            b"[]",
            bad(version=2),
            bad(made="x"),
            bad(made=True),
            bad(extra=1),
            bad(regions=[]),
            bad(regions={R: []}),
            bad(regions={f"x/{R}": []}),
            bad(regions={f"{V}/a/b": []}),
            bad(regions={f"{V}/{R}": {}}),
            bad(regions={f"{V}/{R}": [[1, 0, 2, 0]]}),
            bad(regions={f"{V}/{R}": [[1, 0, 2, 0, G5 + 1]]}),
            bad(regions={f"{V}/{R}": [[1, 0, 0, 0, G1]]}),
            bad(regions={f"{V}/{R}": [[1, 0, 2, 2, G1]]}),
            bad(regions={f"{V}/{R}": [[1, -1, 2, 0, G1]]}),
            bad(regions={f"{V}/{R}": [[1, 0, 2, 0, 1.0]]}),
            bad(regions={f"{V}/{R}": [[1, 0, 2, False, G1]]}),
            bad(regions={f"{V}/{R}": [[1, 32767, 2, 0, G1]]}),
        ]
        for body in bodies:
            with self.subTest(body=body):
                with self.assertRaises(ValueError):
                    crowd.parse_state(body)

    def test_limits(self):
        def state(made=T0, regions=None):
            return json.dumps({"version": 1, "made": made, "regions": regions or {}}).encode()

        # The publisher reads it: it is not to cost more than a full traffic file.
        whole = [[i, 0, 32768, 0, G1] for i in range(4)]
        full = {f"{V}/{R}": whole, f"{V}/Other": whole}
        parsed = crowd.parse_state(state(regions=full))[1]
        self.assertEqual(sum(r.count for runs in parsed.values() for r in runs), traffic_format.MAX_SEGMENTS)
        too_many = dict(full, **{f"{V}/Third": [[0, 0, 1, 0, G1]]})
        bodies = [
            state(regions=too_many),
            state(regions={f"{V}/{R}": [[i, 0, 32768, 0, G1] for i in range(100)]}),
            state(regions={f"{V}/{R}": [[1, 32768, 1, 0, G1]]}),
            state(made=(1 << 40) + 1),
            state(made=int("9" * 400)),
            state(made=-1),
        ]
        for body in bodies:
            with self.subTest(body=body[:60]):
                with self.assertRaises(ValueError):
                    crowd.parse_state(body)
        self.assertEqual(crowd.parse_state(state(made=1 << 40))[0], 1 << 40)

    def test_error_texts_are_short(self):
        long_row = [1, 0, 2, 0, "x" * 100_000]
        long_name = "9" * 100_000 + "/R"
        for doc in [{"version": 1, "made": T0, "regions": {f"{V}/{R}": [long_row]}},
                    {"version": 1, "made": T0, "regions": {f"{V}/{R}": [["y" * 100_000]]}},
                    {"version": 1, "made": T0, "regions": {f"{V}/{R}": "z" * 100_000}},
                    {"version": 1, "made": T0, "regions": {long_name: []}}]:
            with self.assertRaises(ValueError) as raised:
                crowd.parse_state(json.dumps(doc).encode())
            self.assertLessEqual(len(str(raised.exception)), 200)
        with self.assertRaises(ValueError) as raised:
            crowd.parse_state(b"{" + b" " * 100_000 + b"x")
        self.assertLessEqual(len(str(raised.exception)), 200)

    def test_g4_and_g5_are_allowed(self):
        doc = {"version": 1, "made": 0, "regions": {f"{V}/{R}": [[1, 0, 1, 0, G4], [1, 1, 1, 0, G5]]}}
        self.assertEqual(len(crowd.parse_state(json.dumps(doc).encode())[1][(V, R)]), 2)


if __name__ == "__main__":
    unittest.main()
