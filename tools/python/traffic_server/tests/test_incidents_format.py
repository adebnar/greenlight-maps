import unittest
import zlib

from traffic_server import incidents_format as inf


def entry(**kw) -> inf.Entry:
    d = dict(
        kind=inf.INCIDENT_CRASH,
        lat=44.94612,
        lon=-93.34805,
        segment=None,
        closes=False,
        reported=1795800000,
        lanes=(),
        detail="",
        road="",
        heading="",
        location="",
    )
    d.update(kw)
    return inf.Entry(**d)


def raw(data: bytes) -> bytes:
    return zlib.decompress(data)


class IncidentsFormatTest(unittest.TestCase):
    def test_bytes_the_app_reads(self):
        e = entry(
            kind=inf.INCIDENT_STALL,
            lat=44.9,
            lon=-93.25,
            segment=(5, 2, 1),
            closes=True,
            reported=300,
            lanes=(0, 2, 1),
            detail="Hi",
            road="I-94",
            heading="WB",
            location="",
        )
        body = bytes([1, 0, 1]) + bytes([1, 0b111])
        lat = _var(round((44.9 + 90) * 1e5))
        lon = _var(round((-93.25 + 180) * 1e5))
        body += lat + lon + bytes([5, 2, 0xAC, 0x02, 3, 0, 2, 1])
        body += bytes([2]) + b"Hi" + bytes([4]) + b"I-94" + bytes([2]) + b"WB" + bytes([0])
        self.assertEqual(raw(inf.encode([e])), body)

    def test_no_incidents(self):
        self.assertEqual(raw(inf.encode([])), bytes([1, 0, 0]))
        self.assertEqual(inf.decode(inf.encode([])), (0, []))
        self.assertEqual(inf.decode(inf.encode([], 1795825650)), (1795825650, []))

    def test_round_trip_of_each_field(self):
        entries = [
            entry(),
            entry(kind=inf.INCIDENT_STALL, lat=-89.99999, lon=-179.99999, reported=0),
            entry(kind=inf.INCIDENT_ROADWORK, lat=90.0, lon=180.0, segment=(0, 0, 0)),
            entry(kind=inf.INCIDENT_HAZARD, segment=(4294967295, 32767, 1), closes=True, lanes=(2, 2)),
            entry(segment=(7, 3, 1), closes=False, lanes=tuple([0, 1, 2] * 5) + (1,)),
            entry(detail="Debris", road="T.H.100", heading="SB", location="Dale St", reported=1 << 40),
            entry(detail="Ünïcode ☃", road="x" * 64),
        ]
        stamp, got = inf.decode(inf.encode(entries, 1795825650))
        self.assertEqual(stamp, 1795825650)
        self.assertEqual(len(got), len(entries))
        for a, b in zip(entries, got):
            self.assertAlmostEqual(a.lat, b.lat, delta=6e-6)
            self.assertAlmostEqual(a.lon, b.lon, delta=6e-6)
            self.assertEqual(a._replace(lat=0, lon=0), b._replace(lat=0, lon=0))

    def test_order_is_kept(self):
        entries = [entry(reported=r) for r in (5, 3, 9)]
        self.assertEqual([e.reported for e in inf.decode(inf.encode(entries))[1]], [5, 3, 9])

    def test_caps(self):
        # 64 bytes: 63 ASCII and one 2-byte character does not fit; it is cut before the character.
        text = "a" * 63 + "é"
        self.assertEqual(len(text.encode()), 65)
        got = inf.decode(inf.encode([entry(detail=text, road="é" * 40)]))[1][0]
        self.assertEqual(got.detail, "a" * 63)
        self.assertEqual(got.road, "é" * 32)
        got = inf.decode(inf.encode([entry(lanes=tuple(range(3)) * 6)]))[1][0]
        self.assertEqual(got.lanes, (tuple(range(3)) * 6)[:16])
        inf.encode([entry()] * 1000)
        with self.assertRaises(ValueError):
            inf.encode([entry()] * 1001)

    def test_encode_refuses_what_the_app_would_not_read(self):
        for bad in (
            entry(kind=4),
            entry(kind=-1),
            entry(lat=90.1),
            entry(lon=-180.1),
            entry(lat=float("nan")),
            entry(reported=-1),
            entry(lanes=(3,)),
            entry(segment=(1, 0, 2)),
            entry(segment=(-1, 0, 0)),
            entry(segment=(1 << 32, 0, 0)),
            entry(segment=(1, 1 << 15, 0)),
            entry(closes=True),
        ):
            with self.subTest(bad), self.assertRaises(ValueError):
                inf.encode([bad])
        with self.assertRaises(ValueError):
            inf.encode([], -1)

    def test_decode_is_strict(self):
        good = raw(
            inf.encode(
                [
                    entry(segment=(5, 2, 1), closes=True, lanes=(2, 2), detail="d", road="r", heading="h", location="x"),
                    entry(),
                ],
                300,
            )
        )
        inf.decode(zlib.compress(good))
        for n in range(len(good)):
            with self.subTest(truncated_to=n), self.assertRaises(ValueError):
                inf.decode(zlib.compress(good[:n]))
        with self.assertRaises(ValueError):
            inf.decode(zlib.compress(good + b"\0"))
        with self.assertRaises(ValueError):
            inf.decode(zlib.compress(bytes([2]) + good[1:]))
        with self.assertRaises(ValueError):
            inf.decode(good)  # not zlib
        with self.assertRaises(ValueError):
            inf.decode(zlib.compress(good)[:-3])

    def test_decode_rejects_bad_fields(self):
        one = bytearray(raw(inf.encode([entry(segment=(5, 2, 0))], 0)))
        # version, time, count, kind, flags
        self.assertEqual(one[3:5], bytes([0, 1]))
        for kind_pos, value, what in ((3, 4, "kind"), (4, 0b1001, "flag 3"), (4, 0x80, "flag 7"), (4, 0b1000_0001, "")):
            data = bytearray(one)
            data[kind_pos] = value
            with self.subTest(what), self.assertRaises(ValueError):
                inf.decode(zlib.compress(bytes(data)))
        for flags in (0b1000, 0x10, 0x20, 0x40, 0x80):
            data = bytearray(one)
            data[4] = 1 | flags
            with self.subTest(flags), self.assertRaises(ValueError):
                inf.decode(zlib.compress(bytes(data)))
        # Closes without a segment.
        data = bytearray(raw(inf.encode([entry()])))
        data[4] = 0b100
        with self.assertRaises(ValueError):
            inf.decode(zlib.compress(bytes(data)))
        # More than 1,000 incidents, a lane of 3, a string of 65 bytes, invalid UTF-8.
        with self.assertRaises(ValueError):
            inf.decode(zlib.compress(bytes([1, 0]) + _var(1001) + bytes(10)))
        data = raw(inf.encode([entry(lanes=(1,))]))
        with self.assertRaises(ValueError):
            inf.decode(zlib.compress(data.replace(bytes([1, 1]), bytes([1, 3]))))
        data = raw(inf.encode([entry(detail="ab")]))
        with self.assertRaises(ValueError):
            inf.decode(zlib.compress(data.replace(b"ab", b"\xff\xfe")))
        data = raw(inf.encode([entry()]))
        with self.assertRaises(ValueError):
            inf.decode(zlib.compress(data[:-4] + bytes([65]) + b"a" * 65 + bytes(3)))

    def test_decode_inflates_within_a_bound(self):
        # The largest file encode() can write fits, and the bound is what the caps allow.
        biggest = [entry(segment=((1 << 32) - 1, (1 << 15) - 1, 1), reported=(1 << 64) - 1, lanes=(2,) * 16,
                         detail="x" * 64, road="x" * 64, heading="x" * 64, location="x" * 64)] * inf.MAX_ENTRIES
        data = inf.encode(biggest, (1 << 64) - 1)
        self.assertLessEqual(len(raw(data)), inf.MAX_RAW)
        self.assertEqual(len(inf.decode(data)[1]), inf.MAX_ENTRIES)
        self.assertLess(inf.MAX_RAW, 400_000)
        # A few hundred kilobytes that inflate to 128 MB are refused without inflating them.
        bomb = zlib.compressobj(9)
        packed = b"".join(bomb.compress(bytes(1 << 20)) for _ in range(128)) + bomb.flush()
        self.assertLess(len(packed), 200_000)
        import tracemalloc
        tracemalloc.start()
        with self.assertRaises(ValueError):
            inf.decode(packed)
        peak = tracemalloc.get_traced_memory()[1]
        tracemalloc.stop()
        # It inflated no more than the bound.
        self.assertLess(peak, 4 << 20)
        # One more byte than the bound is refused, though it is a whole stream.
        with self.assertRaises(ValueError):
            inf.decode(zlib.compress(bytes(inf.MAX_RAW + 1)))

    def test_decode_refuses_bytes_after_the_stream(self):
        d = inf.encode([entry()], 300)
        inf.decode(d)
        for bad in (d + b"junk", d + d, d + b"\0"):
            with self.subTest(bad), self.assertRaises(ValueError):
                inf.decode(bad)

    def test_decode_refuses_the_reverse_bit_without_a_segment(self):
        data = bytearray(raw(inf.encode([entry()])))
        self.assertEqual(data[4], 0)
        data[4] = 0b010
        with self.assertRaises(ValueError):
            inf.decode(zlib.compress(bytes(data)))

    def test_clean_removes_what_the_phone_hides(self):
        # IsHidden() of libs/traffic/incidents.cpp, among them U+180E, U+2066-U+2069, U+FFF9-U+FFFB, U+E0001 and
        # the tags U+E0020-U+E007F: the server leaves none of them for the phone to strip.
        hidden = [c for c in range(0x110000)
                  if c < 0x20 or 0x7F <= c < 0xA0 or c in (0xAD, 0x061C, 0x180E, 0xFEFF, 0xE0001)
                  or 0x200B <= c <= 0x200F or 0x202A <= c <= 0x202E or 0x2060 <= c <= 0x206F
                  or 0xFFF9 <= c <= 0xFFFB or 0xE0020 <= c <= 0xE007F]
        self.assertEqual([hex(c) for c in hidden if inf.clean(f"a{chr(c)}b") not in ("ab", "a b")], [])

    def test_clean(self):
        self.assertEqual(inf.clean("  a \t\n b\x00\x07c ​‮ d  "), "a bc d")
        self.assertEqual(inf.clean("I-94 WB"), "I-94 WB")
        self.assertEqual(inf.clean(""), "")
        self.assertEqual(inf.clean("é" * 33), "é" * 32)
        self.assertEqual(inf.clean("a" * 63 + "€"), "a" * 63)
        self.assertEqual(inf.clean("a" * 63 + " bc"), "a" * 63)  # no trailing space left
        self.assertEqual(len(inf.clean("😀" * 20).encode()), 64)


def _var(value: int) -> bytes:
    out = bytearray()
    while value >= 0x80:
        out.append((value & 0x7F) | 0x80)
        value >>= 7
    out.append(value)
    return bytes(out)


if __name__ == "__main__":
    unittest.main()
