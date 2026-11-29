#include "testing/testing.hpp"

#include "traffic/incidents.hpp"
#include "traffic/region_file.hpp"
#include "traffic/traffic_info.hpp"
#include "traffic/traffic_server_url.hpp"

#include "coding/reader.hpp"
#include "coding/zlib.hpp"

#include <chrono>
#include <cstdint>
#include <initializer_list>
#include <iterator>
#include <string>
#include <vector>

#include "defines.hpp"

namespace incidents_test
{
using namespace traffic;

// Written by the reference encoder, tools/python/traffic_server/incidents_format.py:
//   cd tools/python && PYTHONDONTWRITEBYTECODE=1 python3 -c "
//   from traffic_server import incidents_format as f
//   e=[f.Entry(1,44.9,-93.25,(5,2,1),True,300,(0,2,1),'Hi','I-94','WB',''),
//      f.Entry(3,-89.99999,179.99999,None,False,1795825000,(),'Débris ☃','T.H.100','SB','Dale St')]
//   print(', '.join('0x%02X'%b for b in f.encode(e,1795825650)))"
std::vector<uint8_t> const kFixture = {
    0x78, 0xDA, 0x63, 0xFC, 0xB4, 0x7F, 0xC5, 0x0D, 0x36, 0x26, 0x46, 0xF6, 0x0B, 0xEB, 0xB6, 0xB3, 0xED, 0xD8,
    0x3B, 0x91, 0x85, 0x95, 0x69, 0x0D, 0x13, 0x33, 0x03, 0x13, 0x23, 0x93, 0x47, 0x26, 0x8B, 0xA7, 0xAE, 0xA5,
    0x09, 0x53, 0xB8, 0x13, 0x03, 0x33, 0x03, 0xE3, 0xFF, 0x85, 0x53, 0x05, 0x5F, 0xEC, 0x02, 0x2A, 0x65, 0xE0,
    0x76, 0x39, 0xBC, 0x32, 0xA9, 0x28, 0xB3, 0x58, 0xE1, 0xD1, 0x8C, 0x66, 0xF6, 0x10, 0x3D, 0x0F, 0x3D, 0x43,
    0x03, 0x03, 0xA6, 0x60, 0x27, 0x76, 0x97, 0xC4, 0x9C, 0x54, 0x85, 0xE0, 0x12, 0x00, 0x41, 0xAA, 0x19, 0xFD};

// TEST_THROW cannot name an exception type, so the type is checked here.
bool Throws(std::vector<uint8_t> const & data)
{
  try
  {
    DeserializeIncidents(data);
  }
  catch (Reader::Exception const &)
  {
    return true;
  }
  return false;
}

std::vector<uint8_t> Deflated(std::vector<uint8_t> const & raw)
{
  using Deflate = coding::ZLib::Deflate;
  std::vector<uint8_t> result;
  Deflate deflate(Deflate::Format::ZLib, Deflate::Level::BestCompression);
  // An empty vector may have no data, and Deflate wants some.
  uint8_t const nothing = 0;
  CHECK(deflate(raw.empty() ? &nothing : raw.data(), raw.size(), std::back_inserter(result)), ());
  return result;
}

std::vector<uint8_t> Inflated(std::vector<uint8_t> const & data)
{
  using Inflate = coding::ZLib::Inflate;
  std::vector<uint8_t> result;
  Inflate inflate(Inflate::Format::ZLib);
  CHECK(inflate(data.data(), data.size(), std::back_inserter(result)), ());
  return result;
}

// The bytes of a file before the compression.
class Raw
{
public:
  Raw & Byte(uint64_t b)
  {
    CHECK_LESS(b, 256, ());
    m_bytes.push_back(static_cast<uint8_t>(b));
    return *this;
  }
  Raw & Bytes(std::initializer_list<uint8_t> bytes)
  {
    m_bytes.insert(m_bytes.end(), bytes);
    return *this;
  }
  Raw & Var(uint64_t value)
  {
    while (value >= 0x80)
    {
      m_bytes.push_back(static_cast<uint8_t>((value & 0x7F) | 0x80));
      value >>= 7;
    }
    m_bytes.push_back(static_cast<uint8_t>(value));
    return *this;
  }
  Raw & String(std::string const & s)
  {
    Byte(s.size());
    m_bytes.insert(m_bytes.end(), s.begin(), s.end());
    return *this;
  }
  Raw & Strings(std::string const & detail = "", std::string const & road = "")
  {
    return String(detail).String(road).String("").String("");
  }
  // A point at Minneapolis without a segment: kind, flags, position, reported, no lanes; the strings follow.
  Raw & Point() { return Byte(0).Byte(0).Var(13494612).Var(8665195).Var(7).Byte(0); }

  std::vector<uint8_t> const & Get() const { return m_bytes; }
  std::vector<uint8_t> Deflated() const { return incidents_test::Deflated(m_bytes); }

private:
  std::vector<uint8_t> m_bytes;
};

// A file of two incidents: a segment that closes the road with lanes and texts, and a point.
Raw Good()
{
  Raw r;
  r.Byte(1).Var(300).Var(2);
  r.Byte(0).Byte(0b111).Var(13494612).Var(8665195).Var(5).Var(2).Var(300).Bytes({2, 2, 2}).String("d");
  r.String("r").String("h").String("x");
  r.Point().Strings();
  return r;
}

UNIT_TEST(Incidents_ReadsTheFileOfTheReferenceEncoder)
{
  auto const incidents = DeserializeIncidents(kFixture);
  TEST_EQUAL(incidents.m_timestamp, 1795825650, ());
  TEST_EQUAL(incidents.m_items.size(), 2, ());

  auto const & a = incidents.m_items[0];
  TEST_EQUAL(a.m_kind, IncidentKind::Stall, ());
  TEST_ALMOST_EQUAL_ABS(a.m_position.m_lat, 44.9, 1e-9, ());
  TEST_ALMOST_EQUAL_ABS(a.m_position.m_lon, -93.25, 1e-9, ());
  TEST(a.m_segment.has_value(), ());
  TEST_EQUAL(*a.m_segment, TrafficInfo::RoadSegmentId(5, 2, TrafficInfo::RoadSegmentId::kReverseDirection), ());
  TEST(a.m_closesRoad, ());
  TEST_EQUAL(a.m_reported, 300, ());
  TEST_EQUAL(a.m_lanes, std::vector<uint8_t>({0, 2, 1}), ());
  TEST_EQUAL(a.m_detail, "Hi", ());
  TEST_EQUAL(a.m_road, "I-94", ());
  TEST_EQUAL(a.m_heading, "WB", ());
  TEST_EQUAL(a.m_crossStreet, "", ());

  auto const & b = incidents.m_items[1];
  TEST_EQUAL(b.m_kind, IncidentKind::Hazard, ());
  TEST_ALMOST_EQUAL_ABS(b.m_position.m_lat, -89.99999, 1e-9, ());
  TEST_ALMOST_EQUAL_ABS(b.m_position.m_lon, 179.99999, 1e-9, ());
  TEST(!b.m_segment.has_value(), ());
  TEST(!b.m_closesRoad, ());
  TEST_EQUAL(b.m_reported, 1795825000, ());
  TEST(b.m_lanes.empty(), ());
  TEST_EQUAL(b.m_detail, "Débris ☃", ());
  TEST_EQUAL(b.m_road, "T.H.100", ());
  TEST_EQUAL(b.m_heading, "SB", ());
  TEST_EQUAL(b.m_crossStreet, "Dale St", ());

  TEST_EQUAL(DeserializeIncidents(kFixture), incidents, ());
}

UNIT_TEST(Incidents_NoIncidents)
{
  auto const incidents = DeserializeIncidents(Raw().Byte(1).Var(0).Var(0).Deflated());
  TEST_EQUAL(incidents.m_timestamp, 0, ());
  TEST(incidents.m_items.empty(), ());
}

UNIT_TEST(Incidents_EdgesOfTheFields)
{
  // The corners of the world, the largest segment, the latest time, all lanes and the longest strings.
  Raw r;
  r.Byte(1).Var(UINT64_MAX).Var(2);
  r.Byte(3).Byte(0b011).Var(180 * 100000).Var(0).Var(UINT32_MAX).Var((1 << 15) - 1).Var(UINT64_MAX);
  r.Byte(16).Bytes({2, 2, 2, 2, 2, 2, 2, 2, 1, 1, 1, 1, 0, 0, 0, 0});
  r.String(std::string(64, 'x')).String(std::string(64, 'a')).String("").String("");
  r.Byte(2).Byte(0b001).Var(0).Var(360 * 100000).Var(0).Var(0).Var(0).Byte(0).Strings();

  auto const incidents = DeserializeIncidents(r.Deflated());
  TEST_EQUAL(incidents.m_timestamp, UINT64_MAX, ());
  TEST_EQUAL(incidents.m_items.size(), 2, ());
  auto const & a = incidents.m_items[0];
  TEST_EQUAL(a.m_position, ms::LatLon(90.0, -180.0), ());
  TEST_EQUAL(*a.m_segment, TrafficInfo::RoadSegmentId(UINT32_MAX, (1 << 15) - 1, 1), ());
  TEST(!a.m_closesRoad, ());
  TEST_EQUAL(a.m_reported, UINT64_MAX, ());
  TEST_EQUAL(a.m_lanes.size(), 16, ());
  TEST_EQUAL(a.m_detail, std::string(64, 'x'), ());
  auto const & b = incidents.m_items[1];
  TEST_EQUAL(b.m_kind, IncidentKind::Roadwork, ());
  TEST_EQUAL(b.m_position, ms::LatLon(-90.0, 180.0), ());
  TEST_EQUAL(*b.m_segment, TrafficInfo::RoadSegmentId(0, 0, 0), ());
  TEST_EQUAL(b.m_reported, 0, ());
}

// The twins of test_decode_is_strict in tests/test_incidents_format.py.
UNIT_TEST(Incidents_OnlyACompleteFileIsRead)
{
  auto const good = Good().Get();
  TEST_EQUAL(DeserializeIncidents(Deflated(good)).m_items.size(), 2, ());
  for (size_t n = 0; n < good.size(); ++n)
    TEST(Throws(Deflated(std::vector<uint8_t>(good.begin(), good.begin() + n))), (n));

  auto longer = good;
  longer.push_back(0);
  TEST(Throws(Deflated(longer)), ());

  auto otherVersion = good;
  otherVersion[0] = 2;
  TEST(Throws(Deflated(otherVersion)), ());
  otherVersion[0] = 0;
  TEST(Throws(Deflated(otherVersion)), ());

  // Not zlib, and a zlib stream that is cut short.
  TEST(Throws(good), ());
  auto const deflated = Deflated(good);
  TEST(Throws(std::vector<uint8_t>(deflated.begin(), deflated.end() - 3)), ());
  TEST(Throws({}), ());
}

// The twins of test_decode_refuses_bytes_after_the_stream.
UNIT_TEST(Incidents_BytesAfterTheStreamThrow)
{
  auto const d = Good().Deflated();
  DeserializeIncidents(d);
  auto withJunk = d;
  withJunk.insert(withJunk.end(), {'j', 'u', 'n', 'k'});
  TEST(Throws(withJunk), ());
  auto twice = d;
  twice.insert(twice.end(), d.begin(), d.end());
  TEST(Throws(twice), ());
  auto withZero = d;
  withZero.push_back(0);
  TEST(Throws(withZero), ());
}

// The twins of test_decode_rejects_bad_fields and test_decode_refuses_the_reverse_bit_without_a_segment.
UNIT_TEST(Incidents_BadFieldsThrow)
{
  auto const withSegment = [](uint8_t kind, uint8_t flags)
  {
    Raw r;
    r.Byte(1).Var(0).Var(1).Byte(kind).Byte(flags).Var(13494612).Var(8665195);
    if (flags & 1)
      r.Var(5).Var(2);
    r.Var(7).Byte(0).Strings();
    return r.Deflated();
  };
  DeserializeIncidents(withSegment(3, 0b001));
  DeserializeIncidents(withSegment(3, 0b111));
  TEST(Throws(withSegment(4, 0b001)), ("kind"));
  TEST(Throws(withSegment(0xFF, 0b001)), ("kind"));
  for (uint8_t const flags : {0b1001, 0x80, 0b1000'0001, 0x11, 0x21, 0x41, 0x81})
    TEST(Throws(withSegment(0, flags)), (flags));
  // Closes or a direction without a segment.
  TEST(Throws(withSegment(0, 0b100)), ());
  TEST(Throws(withSegment(0, 0b010)), ());
  TEST(Throws(withSegment(0, 0b110)), ());

  // Exactly 1,000 incidents are read, and 1,001 complete ones are not.
  auto const points = [](size_t count)
  {
    Raw r;
    r.Byte(1).Var(0).Var(count);
    for (size_t i = 0; i < count; ++i)
      r.Point().Strings();
    return r.Deflated();
  };
  TEST_EQUAL(DeserializeIncidents(points(1000)).m_items.size(), 1000, ());
  TEST(Throws(points(1001)), ());

  auto const point = [](std::initializer_list<uint8_t> lanes, std::string const & detail)
  {
    Raw r;
    r.Byte(1).Var(0).Var(1).Byte(0).Byte(0).Var(13494612).Var(8665195).Var(7).Byte(lanes.size()).Bytes(lanes);
    return r.String(detail).String("").String("").String("").Deflated();
  };
  DeserializeIncidents(point({0, 1, 2}, "ab"));
  TEST(Throws(point({1, 3}, "")), ("a lane of 3"));
  TEST(Throws(point({0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0}, "")), ("17 lanes"));
  TEST(Throws(point({}, "\xff\xfe")), ("not UTF-8"));
  TEST(Throws(point({}, "\xc0\xaf")), ("overlong"));
  TEST(Throws(point({}, "\xed\xa0\x80")), ("a surrogate"));
  TEST(Throws(point({}, "a\xc3")), ("cut in a character"));
  TEST(Throws(point({}, std::string(65, 'a'))), ("65 bytes"));
}

UNIT_TEST(Incidents_NumbersOutOfRangeThrow)
{
  auto const point = [](uint64_t lat, uint64_t lon, uint64_t reported)
  { return Raw().Byte(1).Var(0).Var(1).Byte(0).Byte(0).Var(lat).Var(lon).Var(reported).Byte(0).Strings().Deflated(); };
  DeserializeIncidents(point(180 * 100000, 360 * 100000, UINT64_MAX));
  TEST(Throws(point(180 * 100000 + 1, 0, 0)), ("latitude"));
  TEST(Throws(point(0, 360 * 100000 + 1, 0)), ("longitude"));

  auto const segment = [](uint64_t fid, uint64_t idx)
  { return Raw().Byte(1).Var(0).Var(1).Byte(0).Byte(1).Var(0).Var(0).Var(fid).Var(idx).Var(0).Byte(0).Strings(); };
  DeserializeIncidents(segment(UINT32_MAX, (1 << 15) - 1).Deflated());
  TEST(Throws(segment(uint64_t{1} << 32, 0).Deflated()), ("feature id"));
  TEST(Throws(segment(0, 1 << 15).Deflated()), ("segment index"));

  // A varuint of 2^64 and one of 11 bytes.
  std::vector<uint8_t> const tooLarge = {1, 0x80, 0x80, 0x80, 0x80, 0x80, 0x80, 0x80, 0x80, 0x80, 0x02, 0};
  TEST(Throws(Deflated(tooLarge)), ());
  std::vector<uint8_t> const tooLong = {1, 0x80, 0x80, 0x80, 0x80, 0x80, 0x80, 0x80, 0x80, 0x80, 0x80, 0x00, 0};
  TEST(Throws(Deflated(tooLong)), ());
  std::vector<uint8_t> const largest = {1, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0x01, 0};
  TEST_EQUAL(DeserializeIncidents(Deflated(largest)).m_timestamp, UINT64_MAX, ());
}

// Control and format characters are not shown, whatever the server sends.
UNIT_TEST(Incidents_ControlCharactersAreRemoved)
{
  auto const detail = [](std::string const & s)
  { return DeserializeIncidents(Raw().Byte(1).Var(0).Var(1).Point().Strings(s).Deflated()).m_items[0].m_detail; };
  TEST_EQUAL(detail("I-94 WB"), "I-94 WB", ());
  TEST_EQUAL(detail("a\tb\nc"), "a b c", ());
  TEST_EQUAL(detail(std::string("a\0b\x07"
                                "c\x7f",
                                6)),
             "abc", ());
  // C1 controls, a right-to-left override and a zero width space.
  TEST_EQUAL(detail("a\xc2\x85"
                    "b\xe2\x80\xae"
                    "c\xe2\x80\x8b"
                    "d"),
             "abcd", ());
  // An Arabic letter mark is removed; a line or paragraph separator leaves a space, as on the server.
  TEST_EQUAL(detail("a\xd8\x9c"
                    "b"),
             "ab", ());
  TEST_EQUAL(detail("a\xe2\x80\xa8"
                    "b\xe2\x80\xa9"
                    "c"),
             "a b c", ());
  // Other invisible format characters: the Mongolian vowel separator, a bidi isolate, the interlinear annotation
  // marks, a language tag and tag characters (which spell hidden text after an emoji flag).
  TEST_EQUAL(detail("a\xe1\xa0\x8e"
                    "b\xe2\x81\xa6"
                    "c\xe2\x81\xa9"
                    "d\xef\xbf\xb9"
                    "e\xef\xbf\xbb"
                    "f\xf3\xa0\x80\x81"
                    "g\xf3\xa0\x80\xa0"
                    "h\xf3\xa0\x81\xbf"
                    "i"),
             "abcdefghi", ());
  // The neighbours stay.
  TEST_EQUAL(detail("\xe1\xa0\x8d\xef\xbf\xb8\xef\xbf\xbc\xf3\xa0\x80\x82\xf3\xa0\x82\x80"),
             "\xe1\xa0\x8d\xef\xbf\xb8\xef\xbf\xbc\xf3\xa0\x80\x82\xf3\xa0\x82\x80", ());
  TEST_EQUAL(detail("\n Dale St \r"), "Dale St", ());
  TEST_EQUAL(detail("é ☃ 😀"), "é ☃ 😀", ());
}

// The twins of test_decode_inflates_within_a_bound.
UNIT_TEST(Incidents_InflatesWithinABound)
{
  // The bound of incidents_format.MAX_RAW.
  TEST_EQUAL(kMaxIncidentsRawSize, 329021, ());

  // The largest file there can be fits.
  Raw biggest;
  biggest.Byte(1).Var(UINT64_MAX).Var(kMaxIncidents);
  for (size_t i = 0; i < kMaxIncidents; ++i)
  {
    biggest.Byte(3).Byte(0b111).Var(18000000).Var(36000000).Var(UINT32_MAX).Var((1 << 15) - 1).Var(UINT64_MAX);
    biggest.Byte(16).Bytes({2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2});
    for (int s = 0; s < 4; ++s)
      biggest.String(std::string(64, 'x'));
  }
  TEST_LESS_OR_EQUAL(biggest.Get().size(), kMaxIncidentsRawSize, ());
  TEST_EQUAL(DeserializeIncidents(biggest.Deflated()).m_items.size(), kMaxIncidents, ());

  // A small download that would inflate to 4 MB, far over the bound, is refused during inflation, at the bound.
  std::vector<uint8_t> bomb(4 << 20, 0);
  bomb[0] = 1;
  auto const packed = Deflated(bomb);
  bomb = {};
  TEST_LESS(packed.size(), 200000, ());
  auto const started = std::chrono::steady_clock::now();
  TEST(Throws(packed), ());
  TEST_LESS(std::chrono::steady_clock::now() - started, std::chrono::seconds(1), ());

  // One byte more than the bound, though a whole stream.
  TEST(Throws(Deflated(std::vector<uint8_t>(kMaxIncidentsRawSize + 1, 0))), ());
}

UNIT_TEST(Incidents_RawFixtureIsWhatTheSpecSays)
{
  // Version, time, count, then kind and flags of the first incident.
  auto const raw = Inflated(kFixture);
  std::vector<uint8_t> const head = {1, 0xF2, 0xBF, 0xA8, 0xD8, 0x06, 2, 1, 0b111};
  TEST(std::equal(head.begin(), head.end(), raw.begin()), (raw));
}

UNIT_TEST(Incidents_DebugPrint)
{
  auto const incidents = DeserializeIncidents(kFixture);
  auto const s = DebugPrint(incidents.m_items[0]);
  TEST(s.find("Stall") != std::string::npos, (s));
  TEST(s.find("I-94") != std::string::npos, (s));
  TEST_EQUAL(DebugPrint(IncidentKind::Roadwork), "Roadwork", ());
}

UNIT_TEST(Incidents_EmptyBaseUrlIsNoIncidents)
{
  SetBaseUrl("");
  std::string etag = "x";
  IncidentsResponse response;
  TEST(!ReceiveIncidents(MwmSet::MwmId(), 0, etag, response), ());
  TEST_EQUAL(etag, "x", ());
  // A build with a default server in private.h has no empty URL; a region that is not alive is then not requested.
  if (GetBaseUrl().empty())
    TEST_EQUAL(response.m_availability, TrafficInfo::Availability::NoData, ());
  else
    TEST_EQUAL(response.m_availability, TrafficInfo::Availability::Unknown, ());
}

UNIT_TEST(TrafficInfo_MakeRemoteURLOfIncidents)
{
  auto const url = [](std::string const & base)
  { return MakeRemoteURL(base, "US_Minnesota_Minneapolis", 261115, TRAFFIC_INCIDENTS_FILE_EXTENSION); };
  TEST_EQUAL(url("http://h/t/"), "http://h/t/261115/US_Minnesota_Minneapolis.incidents", ());
  TEST_EQUAL(url(""), "", ());
}
}  // namespace incidents_test
