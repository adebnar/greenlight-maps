#include "testing/testing.hpp"

#include "traffic/speed_groups.hpp"
#include "traffic/traffic_info.hpp"

#include "platform/local_country_file.hpp"
#include "platform/platform_tests_support/writable_dir_changer.hpp"

#include "indexer/mwm_set.hpp"

#include "base/base.hpp"
#include "base/logging.hpp"

#include "coding/bit_streams.hpp"
#include "coding/elias_coder.hpp"
#include "coding/reader.hpp"
#include "coding/varint.hpp"
#include "coding/write_to_sink.hpp"
#include "coding/writer.hpp"
#include "coding/zlib.hpp"

#include <algorithm>
#include <cstdint>
#include <iterator>
#include <map>
#include <memory>
#include <string>
#include <vector>

#include "defines.hpp"
#include "private.h"

// Needed to access private method TraffficInfo::UpdateTrafficData
namespace traffic
{

namespace
{
class TestMwmSet : public MwmSet
{
protected:
  // MwmSet overrides:
  std::unique_ptr<MwmInfo> CreateInfo(platform::LocalCountryFile const &) const override
  {
    std::unique_ptr<MwmInfo> info(new MwmInfo());
    info->m_version.SetFormat(version::Format::lastFormat);
    return info;
  }

  std::unique_ptr<MwmValue> CreateValue(MwmInfo & info) const override
  {
    return std::make_unique<MwmValue>(info.GetLocalFile());
  }
};

// TEST_THROW cannot name an exception type, so the type is checked here.
template <typename Fn>
bool ThrowsReaderException(Fn && fn)
{
  try
  {
    fn();
  }
  catch (Reader::Exception const &)
  {
    return true;
  }
  return false;
}

// Writes traffic keys of |numFeatures| two-way features with |numSegs| segments each.
std::vector<uint8_t> MakeKeysData(uint64_t numFeatures, uint64_t numSegs)
{
  std::vector<uint8_t> data;
  MemWriter<std::vector<uint8_t>> writer(data);
  WriteToSink(writer, TrafficInfo::kLatestKeysVersion);
  WriteVarUint(writer, numFeatures);
  {
    BitWriter<decltype(writer)> bitWriter(writer);
    for (uint64_t i = 0; i < numFeatures; ++i)
      coding::GammaCoder::Encode(bitWriter, 2 /* fid difference of 1 */);
    for (uint64_t i = 0; i < numFeatures; ++i)
      coding::GammaCoder::Encode(bitWriter, numSegs + 1);
    for (uint64_t i = 0; i < numFeatures; ++i)
      bitWriter.Write(0 /* two-way */, 1);
  }
  return data;
}
std::vector<uint8_t> Deflated(std::vector<uint8_t> const & raw)
{
  using Deflate = coding::ZLib::Deflate;
  std::vector<uint8_t> result;
  Deflate deflate(Deflate::Format::ZLib, Deflate::Level::BestCompression);
  deflate(raw.data(), raw.size(), std::back_inserter(result));
  return result;
}

// The traffic values of |values| as they are before the compression.
std::vector<uint8_t> SerializeUncompressed(TrafficInfo::SegmentValues const & values)
{
  using Inflate = coding::ZLib::Inflate;
  std::vector<uint8_t> compressed;
  TrafficInfo::SerializeTrafficValues(values, 0 /* timestamp */, compressed);
  std::vector<uint8_t> raw;
  Inflate inflate(Inflate::Format::ZLib);
  CHECK(inflate(compressed.data(), compressed.size(), std::back_inserter(raw)), ());
  return raw;
}
}  // namespace

/// @todo Need TRAFFIC_DATA_BASE_URL for this test.
/*
UNIT_TEST(TrafficInfo_RemoteFile)
{
  std::string const kMapTestDir = "traffic-test";
  WritableDirChanger writableDirChanger(kMapTestDir);
  {
    TestMwmSet mwmSet;
    auto const & r =
        mwmSet.Register(platform::LocalCountryFile::MakeForTesting("traffic_data_test"));
    TrafficInfo trafficInfo(r.first, r.first.GetInfo()->GetVersion());
    std::string etag;
    TEST(trafficInfo.ReceiveTrafficData(etag), ());
  }
  {
    TestMwmSet mwmSet;
    auto const & r =
        mwmSet.Register(platform::LocalCountryFile::MakeForTesting("traffic_data_test2"));
    TrafficInfo trafficInfo(r.first, r.first.GetInfo()->GetVersion());
    std::string etag;
    TEST(!trafficInfo.ReceiveTrafficData(etag), ());
  }
  {
    TestMwmSet mwmSet;
    auto const & r =
        mwmSet.Register(platform::LocalCountryFile::MakeForTesting("traffic_data_test", 101010));
    TrafficInfo trafficInfo(r.first, r.first.GetInfo()->GetVersion());
    std::string etag;
    TEST(trafficInfo.ReceiveTrafficData(etag), ());
  }
}
*/

UNIT_TEST(TrafficInfo_Serialization)
{
  std::vector<TrafficInfo::RoadSegmentId> const keys = {
      TrafficInfo::RoadSegmentId(0, 0, 0), TrafficInfo::RoadSegmentId(1, 0, 0),
      TrafficInfo::RoadSegmentId(1, 0, 1), TrafficInfo::RoadSegmentId(5, 0, 0),
      TrafficInfo::RoadSegmentId(5, 0, 1), TrafficInfo::RoadSegmentId(5, 1, 0),
      TrafficInfo::RoadSegmentId(5, 1, 1), TrafficInfo::RoadSegmentId(4294967295, 0, 0),
  };

  std::vector<uint8_t> buf;
  TrafficInfo::SerializeTrafficKeys(keys, buf);

  std::vector<TrafficInfo::RoadSegmentId> deserializedKeys;
  TrafficInfo::DeserializeTrafficKeys(buf, deserializedKeys);

  TEST(is_sorted(keys.begin(), keys.end()), ());
  TEST(is_sorted(deserializedKeys.begin(), deserializedKeys.end()), ());
  TEST_EQUAL(keys, deserializedKeys, ());
}

UNIT_TEST(TrafficInfo_Values_RoundTrip)
{
  TrafficInfo::SegmentValues values = {
      {TrafficInfo::RoadSegmentId(0, 0, 0), {SpeedGroup::G0, Provenance::Official}},
      {TrafficInfo::RoadSegmentId(1, 0, 0), {SpeedGroup::G1, Provenance::Crowd}},
      {TrafficInfo::RoadSegmentId(1, 0, 1), {SpeedGroup::G3, Provenance::Official}},
      {TrafficInfo::RoadSegmentId(5, 0, 0), {SpeedGroup::G2, Provenance::Official}},
      {TrafficInfo::RoadSegmentId(5, 0, 1), {SpeedGroup::G2, Provenance::Official}},
      {TrafficInfo::RoadSegmentId(5, 1, 0), {SpeedGroup::G2, Provenance::Official}},
      {TrafficInfo::RoadSegmentId(5, 1, 1), {SpeedGroup::G5, Provenance::Crowd}},
      {TrafficInfo::RoadSegmentId(5, 32767, 1), {SpeedGroup::G4, Provenance::Official}},
      {TrafficInfo::RoadSegmentId(4294967295, 7, 0), {SpeedGroup::TempBlock, Provenance::Official}},
  };

  std::vector<uint8_t> buf;
  TrafficInfo::SerializeTrafficValues(values, 0 /* timestamp */, buf);

  TrafficInfo::SegmentValues out;
  uint64_t timestamp = 0;
  TrafficInfo::DeserializeTrafficValues(buf, out, timestamp);
  std::sort(out.begin(), out.end(), [](auto const & a, auto const & b) { return a.first < b.first; });
  TEST_EQUAL(values, out, ());
}

UNIT_TEST(TrafficInfo_Values_EmptyRoundTrip)
{
  std::vector<uint8_t> buf;
  TrafficInfo::SerializeTrafficValues({}, 0 /* timestamp */, buf);
  TrafficInfo::SegmentValues out = {{TrafficInfo::RoadSegmentId(1, 0, 0), {}}};
  uint64_t timestamp = 0;
  TrafficInfo::DeserializeTrafficValues(buf, out, timestamp);
  TEST(out.empty(), ());
}

// The file says when it was made, so that the app can tell that a server has stopped making them.
UNIT_TEST(TrafficInfo_Values_TimestampRoundTrip)
{
  TrafficInfo::SegmentValues const values = {
      {TrafficInfo::RoadSegmentId(5, 1, 0), {SpeedGroup::G2, Provenance::Official}}};
  for (uint64_t const written : {uint64_t{0}, uint64_t{1}, uint64_t{1795825650}, uint64_t{1} << 40})
  {
    std::vector<uint8_t> buf;
    TrafficInfo::SerializeTrafficValues(values, written, buf);
    TrafficInfo::SegmentValues out;
    uint64_t timestamp = 77;
    TrafficInfo::DeserializeTrafficValues(buf, out, timestamp);
    TEST_EQUAL(timestamp, written, ());
    TEST_EQUAL(out, values, ());
  }

  // The timestamp of a file that cannot be read is not taken.
  TrafficInfo::SegmentValues out;
  uint64_t timestamp = 77;
  TEST(ThrowsReaderException([&]
  { TrafficInfo::DeserializeTrafficValues(Deflated({TrafficInfo::kLatestValuesVersion, 5, 1}), out, timestamp); }),
       ());
  TEST_EQUAL(timestamp, 77, ());
  // A timestamp that never ends.
  TEST(ThrowsReaderException(
           [&]
  {
    TrafficInfo::DeserializeTrafficValues(
        Deflated({TrafficInfo::kLatestValuesVersion, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF}),
        out, timestamp);
  }),
       ());
}

UNIT_TEST(TrafficInfo_IsOutdated)
{
  uint64_t const now = 1795825650;
  uint64_t const maxAge = TrafficInfo::kMaxDataAgeSec;
  TEST_EQUAL(maxAge, 15 * 60, ());
  TEST(!TrafficInfo::IsOutdated(now, now), ());
  TEST(!TrafficInfo::IsOutdated(now - maxAge, now), ());
  TEST(TrafficInfo::IsOutdated(now - maxAge - 1, now), ());
  TEST(TrafficInfo::IsOutdated(1, now), ());
  // Not dated: files made by hand for a test never expire.
  TEST(!TrafficInfo::IsOutdated(0, now), ());
  // A server whose clock is ahead of the phone's, or a phone whose clock is behind.
  TEST(!TrafficInfo::IsOutdated(now + 3600, now), ());
  TEST(!TrafficInfo::IsOutdated(now, 0), ());
}

// The time of the server, from the Date header of its answer: what the age of traffic is measured
// against, so that a phone with a wrong clock sees the same traffic as any other.
UNIT_TEST(TrafficInfo_ParseHttpDate)
{
  TEST_EQUAL(TrafficInfo::ParseHttpDate("Sat, 28 Nov 2026 16:04:44 GMT"), 1795881884, ());
  TEST_EQUAL(TrafficInfo::ParseHttpDate("  Sat, 28 Nov 2026 16:04:44 GMT\r"), 1795881884, ());
  TEST_EQUAL(TrafficInfo::ParseHttpDate("Thu, 01 Jan 1970 00:00:01 GMT"), 1, ());
  TEST_EQUAL(TrafficInfo::ParseHttpDate("Thu, 29 Feb 2024 23:59:59 GMT"), 1709251199, ());
  // Anything else is no time: the clock of the phone is used then.
  for (auto const * bad :
       {"", "now", "Sat, 28 Nov 2026 16:04:44", "Sat, 28 Nov 2026 16:04:44 CET", "Sat, 28 Foo 2026 16:04:44 GMT",
        "Sat, 32 Nov 2026 16:04:44 GMT", "Sat, 28 Nov 2026 24:04:44 GMT", "Sat, 28 Nov 2026 16:60:44 GMT",
        "Sat, 28 Nov 1969 16:04:44 GMT", "Sat, 28 Nov 99999999999 16:04:44 GMT", "Saturday, 28-Nov-26 16:04:44 GMT",
        "Sat, 28 Nov 2026 16:04:44 GMT and more", "1795881884"})
    TEST_EQUAL(TrafficInfo::ParseHttpDate(bad), 0, (bad));
}

// Traffic that says what the traffic before it said is no reason to draw the roads or build the route again.
UNIT_TEST(TrafficInfo_ContentHash)
{
  TrafficInfo::SegmentValues const values = {
      {TrafficInfo::RoadSegmentId(5, 1, 0), {SpeedGroup::G2, Provenance::Official}},
      {TrafficInfo::RoadSegmentId(5, 2, 0), {SpeedGroup::G2, Provenance::Official}},
      {TrafficInfo::RoadSegmentId(9, 0, 1), {SpeedGroup::G4, Provenance::Crowd}},
  };
  auto const hashOf = [](TrafficInfo::SegmentValues const & v)
  {
    TrafficInfo info;
    info.UpdateTrafficData(v);
    return info.GetContentHash();
  };

  TEST_EQUAL(hashOf(values), hashOf(values), ());
  auto reversed = values;
  std::reverse(reversed.begin(), reversed.end());
  TEST_EQUAL(hashOf(values), hashOf(reversed), ());

  auto other = values;
  other[1].second.m_group = SpeedGroup::G3;
  TEST_NOT_EQUAL(hashOf(values), hashOf(other), ());
  other = values;
  other[2].second.m_provenance = Provenance::Official;
  TEST_NOT_EQUAL(hashOf(values), hashOf(other), ());
  other = values;
  other[2].first = TrafficInfo::RoadSegmentId(9, 0, 0);
  TEST_NOT_EQUAL(hashOf(values), hashOf(other), ());
  other = values;
  other.pop_back();
  TEST_NOT_EQUAL(hashOf(values), hashOf(other), ());
  TEST_NOT_EQUAL(hashOf(values), hashOf({}), ());
}

// A jam is a stretch of consecutive segments with one value; it must cost a few bytes, not a few per segment.
UNIT_TEST(TrafficInfo_Values_StretchIsStoredAsOneRun)
{
  TrafficInfo::SegmentValues values;
  for (uint16_t i = 100; i < 1100; ++i)
    values.push_back({TrafficInfo::RoadSegmentId(777777, i, 1), {SpeedGroup::G1, Provenance::Official}});

  std::vector<uint8_t> const raw = SerializeUncompressed(values);
  // Version, no timestamp, one run: feature id (3 bytes), first segment (1), length (2), flags (1).
  TEST_EQUAL(raw.size(), 1 + 1 + 1 + 3 + 1 + 2 + 1, ());

  TrafficInfo::SegmentValues out;
  uint64_t timestamp = 0;
  TrafficInfo::DeserializeTrafficValues(Deflated(raw), out, timestamp);
  TEST_EQUAL(values, out, ());
}

namespace
{
// Counts the bytes that a container asks for.
template <typename T>
struct CountingAllocator
{
  using value_type = T;

  explicit CountingAllocator(size_t & bytes) : m_bytes(&bytes) {}
  template <typename U>
  CountingAllocator(CountingAllocator<U> const & other) : m_bytes(other.m_bytes)
  {}

  T * allocate(size_t n)
  {
    *m_bytes += n * sizeof(T);
    return std::allocator<T>().allocate(n);
  }
  void deallocate(T * p, size_t n) { std::allocator<T>().deallocate(p, n); }

  template <typename U>
  bool operator==(CountingAllocator<U> const & other) const
  {
    return m_bytes == other.m_bytes;
  }

  size_t * m_bytes;
};
}  // namespace

// The cache of traffic counts what the coloring really takes, so that its limit means what it says.
UNIT_TEST(TrafficInfo_ColoringMemorySize)
{
  using Coloring = TrafficInfo::Coloring;
  size_t bytes = 0;
  CountingAllocator<Coloring::value_type> allocator(bytes);
  std::map<Coloring::key_type, Coloring::mapped_type, Coloring::key_compare, decltype(allocator)> coloring(allocator);
  size_t constexpr kSegments = 100000;
  for (uint32_t fid = 0; fid < kSegments; ++fid)
    coloring.emplace(TrafficInfo::RoadSegmentId(fid, 0, 0), SpeedGroup::G3);

  // An allocation of malloc takes a multiple of 16 bytes, at least.
  size_t const asked = bytes / kSegments;
  size_t const allocated = (asked + 15) / 16 * 16;
  size_t const estimate = TrafficInfo::ColoringMemorySize(kSegments) / kSegments;
  LOG(LINFO, ("Bytes per segment: asked", asked, "allocated", allocated, "estimated", estimate));
  TEST_GREATER_OR_EQUAL(estimate, allocated, ());
  TEST_LESS_OR_EQUAL(estimate, allocated + 16, ());
  TEST_EQUAL(TrafficInfo::ColoringMemorySize(0), 0, ());
}

UNIT_TEST(TrafficInfo_UpdateTrafficData)
{
  TrafficInfo::RoadSegmentId const a(0, 0, 0);
  TrafficInfo::RoadSegmentId const b(1, 0, 0);
  TrafficInfo::RoadSegmentId const c(1, 0, 1);

  TrafficInfo info;
  info.UpdateTrafficData({{a, {SpeedGroup::G1, Provenance::Official}},
                          {b, {SpeedGroup::G2, Provenance::Crowd}},
                          {c, {SpeedGroup::G3, Provenance::Official}}});
  TEST_EQUAL(info.GetSpeedGroup(a), SpeedGroup::G1, ());
  TEST_EQUAL(info.GetSpeedGroup(b), SpeedGroup::G2, ());
  TEST_EQUAL(info.GetSpeedGroup(c), SpeedGroup::G3, ());
  TEST(!info.IsCrowdSourced(a), ());
  TEST(info.IsCrowdSourced(b), ());
  TEST(!info.IsCrowdSourced(c), ());

  // What the new data does not mention has no traffic any more.
  info.UpdateTrafficData({{a, {SpeedGroup::G4, Provenance::Crowd}}, {c, {SpeedGroup::Unknown, Provenance::Crowd}}});
  TEST_EQUAL(info.GetSpeedGroup(a), SpeedGroup::G4, ());
  TEST_EQUAL(info.GetSpeedGroup(b), SpeedGroup::Unknown, ());
  TEST_EQUAL(info.GetSpeedGroup(c), SpeedGroup::Unknown, ());
  TEST(info.IsCrowdSourced(a), ());
  TEST(!info.IsCrowdSourced(b), ());
  // A segment without a known speed group carries no provenance.
  TEST(!info.IsCrowdSourced(c), ());
  TEST_EQUAL(info.GetColoring().size(), 1, ());
}

UNIT_TEST(TrafficInfo_UpdateTrafficData_LastValueOfSegmentWins)
{
  TrafficInfo::RoadSegmentId const a(3, 2, 0);
  TrafficInfo info;
  info.UpdateTrafficData({{a, {SpeedGroup::G1, Provenance::Crowd}}, {a, {SpeedGroup::G4, Provenance::Official}}});
  TEST_EQUAL(info.GetSpeedGroup(a), SpeedGroup::G4, ());
  TEST(!info.IsCrowdSourced(a), ());
}

UNIT_TEST(TrafficInfo_BadValuesThrow)
{
  TrafficInfo::SegmentValues out;
  uint64_t timestamp = 0;
  std::string const html = "<html>Sign in to Wi-Fi</html>";
  TEST(
      ThrowsReaderException([&] { TrafficInfo::DeserializeTrafficValues({html.begin(), html.end()}, out, timestamp); }),
      ());
  TEST(ThrowsReaderException([&] { TrafficInfo::DeserializeTrafficValues({}, out, timestamp); }), ());

  TrafficInfo::SegmentValues values;
  for (uint32_t fid = 0; fid < 1000; ++fid)
    values.push_back({TrafficInfo::RoadSegmentId(fid * 7, fid % 5, fid % 2), {SpeedGroup::G2, Provenance::Crowd}});
  std::vector<uint8_t> good;
  TrafficInfo::SerializeTrafficValues(values, 0 /* timestamp */, good);
  std::vector<uint8_t> truncated(good.begin(), good.begin() + good.size() / 2);
  TEST(ThrowsReaderException([&] { TrafficInfo::DeserializeTrafficValues(truncated, out, timestamp); }), ());
}

UNIT_TEST(TrafficInfo_ValuesOfOtherVersionThrow)
{
  TrafficInfo::SegmentValues out;
  uint64_t timestamp = 0;
  // The dense format that needed the keys (1), the format without a timestamp (2) and one to come.
  TEST(ThrowsReaderException([&] { TrafficInfo::DeserializeTrafficValues(Deflated({1, 0}), out, timestamp); }), ());
  TEST(ThrowsReaderException([&] { TrafficInfo::DeserializeTrafficValues(Deflated({2, 0}), out, timestamp); }), ());
  TEST(ThrowsReaderException([&] { TrafficInfo::DeserializeTrafficValues(Deflated({2, 0, 0}), out, timestamp); }), ());
  TEST(ThrowsReaderException([&] { TrafficInfo::DeserializeTrafficValues(Deflated({4, 0, 0}), out, timestamp); }), ());
  TEST_EQUAL(TrafficInfo::kLatestValuesVersion, 3, ());
  TrafficInfo::DeserializeTrafficValues(Deflated({3, 0, 0}), out, timestamp);
}

UNIT_TEST(TrafficInfo_MalformedRunsThrow)
{
  uint8_t const v = TrafficInfo::kLatestValuesVersion;
  TrafficInfo::SegmentValues out;
  uint64_t timestamp = 0;
  auto const throws = [&](std::vector<uint8_t> const & raw)
  { return ThrowsReaderException([&] { TrafficInfo::DeserializeTrafficValues(Deflated(raw), out, timestamp); }); };

  // One run: feature 5, first segment 2, three segments, G1 in the reverse direction.
  TrafficInfo::DeserializeTrafficValues(Deflated({v, 0, 1, 5, 2, 2, 0x11}), out, timestamp);
  TEST_EQUAL(out.size(), 3, ());
  TEST_EQUAL(out.back().first, TrafficInfo::RoadSegmentId(5, 4, 1), ());
  TEST_EQUAL(out.back().second, (TrafficValue{SpeedGroup::G1, Provenance::Official}), ());

  // More runs declared than there are.
  TEST(throws({v, 0, 2, 5, 2, 2, 0x11}), ());
  // 2^31 runs declared in a few bytes: rejected before anything is allocated.
  TEST(throws({v, 0, 0x80, 0x80, 0x80, 0x80, 0x08, 5, 2, 2, 0x11}), ());
  // Bytes after the last run.
  TEST(throws({v, 0, 1, 5, 2, 2, 0x11, 0}), ());
  // Unused bits of the flags are set.
  TEST(throws({v, 0, 1, 5, 2, 2, 0x31}), ());
  // The run ends after the last segment index a feature can have (32767).
  TEST(throws({v, 0, 1, 5, 0xFF, 0xFF, 0x01, 1, 0x11}), ());
  TEST(throws({v, 0, 1, 5, 0, 0x80, 0x80, 0x02, 0x11}), ());
  // The first segment is after the last one a feature can have, by one and by a lot.
  TEST(throws({v, 0, 1, 5, 0x80, 0x80, 0x02, 0, 0x11}), ());
  TEST(throws({v, 0, 1, 5, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0x01, 0, 0x11}), ());
  TEST(throws({v, 0, 1, 5, 0, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0x01, 0x11}), ());
  // What was read before is kept when the new data is bad.
  TEST_EQUAL(out.size(), 3, ());
  // The feature id does not fit 32 bits: one id of 2^32, and two ids that add up to it.
  TEST(throws({v, 0, 1, 0x80, 0x80, 0x80, 0x80, 0x10, 0, 0, 0x11}), ());
  TEST(throws({v, 0, 2, 0xFF, 0xFF, 0xFF, 0xFF, 0x0F, 0, 0, 0x11, 1, 0, 0, 0x11}), ());
  // A number that never ends.
  TEST(throws({v, 0, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF}), ());
}

// A small file must not be able to make the app allocate gigabytes.
UNIT_TEST(TrafficInfo_TooManyValuesThrow)
{
  // Each run covers all 32768 segments a feature can have.
  std::vector<uint8_t> raw = {TrafficInfo::kLatestValuesVersion, 0, 40};
  for (int i = 0; i < 40; ++i)
    raw.insert(raw.end(), {1, 0, 0xFF, 0xFF, 0x01, 0x02});
  TEST_GREATER(40 * 32768, TrafficInfo::kMaxSegmentsCount, ());

  TrafficInfo::SegmentValues out;
  uint64_t timestamp = 0;
  TEST(ThrowsReaderException([&] { TrafficInfo::DeserializeTrafficValues(Deflated(raw), out, timestamp); }), ());

  // Exactly as many segments as are accepted, and one more.
  TEST_EQUAL(32 * 32768, TrafficInfo::kMaxSegmentsCount, ());
  std::vector<uint8_t> full = {TrafficInfo::kLatestValuesVersion, 0, 32};
  for (int i = 0; i < 32; ++i)
    full.insert(full.end(), {1, 0, 0xFF, 0xFF, 0x01, 0x02});
  TrafficInfo::DeserializeTrafficValues(Deflated(full), out, timestamp);
  TEST_EQUAL(out.size(), TrafficInfo::kMaxSegmentsCount, ());
  full[2] = 33;
  full.insert(full.end(), {1, 0, 0, 0x02});
  TEST(ThrowsReaderException([&] { TrafficInfo::DeserializeTrafficValues(Deflated(full), out, timestamp); }), ());

  // A lot of zeros compress to almost nothing, and are not traffic either.
  std::vector<uint8_t> bomb(64 << 20, 0);
  bomb[0] = TrafficInfo::kLatestValuesVersion;
  TEST(ThrowsReaderException([&] { TrafficInfo::DeserializeTrafficValues(Deflated(bomb), out, timestamp); }), ());
}

UNIT_TEST(TrafficInfo_BadKeysThrow)
{
  std::vector<TrafficInfo::RoadSegmentId> out;
  TEST(ThrowsReaderException([&] { TrafficInfo::DeserializeTrafficKeys({0x7F, 0x01, 0x02}, out); }), ());
  TEST(ThrowsReaderException([&] { TrafficInfo::DeserializeTrafficKeys({}, out); }), ());
  // Version 0, then a feature count far beyond what three bytes can hold.
  TEST(ThrowsReaderException([&] { TrafficInfo::DeserializeTrafficKeys({0x00, 0xFF, 0xFF, 0xFF, 0x7F, 0x00}, out); }),
       ());
}

UNIT_TEST(TrafficInfo_MakeRemoteURL)
{
  auto const kExt = TRAFFIC_FILE_EXTENSION;
  TEST_EQUAL(TrafficInfo::MakeRemoteURL("http://h/t/", "US_Minnesota_Minneapolis", 261115, kExt),
             "http://h/t/261115/US_Minnesota_Minneapolis.traffic", ());
  TEST_EQUAL(TrafficInfo::MakeRemoteURL("http://h/t/", "Cote d'Ivoire", 261115, kExt),
             "http://h/t/261115/Cote%20d%27Ivoire.traffic", ());
  TEST_EQUAL(TrafficInfo::MakeRemoteURL("", "US_Minnesota_Minneapolis", 261115, kExt), "", ());
}

UNIT_TEST(TrafficInfo_BaseUrlOverride)
{
  SetBaseUrl("http://127.0.0.1:8000/");
  TEST_EQUAL(GetBaseUrl(), IF_DEBUG_ELSE("http://127.0.0.1:8000/", std::string(TRAFFIC_DATA_BASE_URL)), ());
  SetBaseUrl("");
  TEST_EQUAL(GetBaseUrl(), std::string(TRAFFIC_DATA_BASE_URL), ());
}

// An override saved by a debug build, or by an older build, does not reach a release build.
UNIT_TEST(TrafficInfo_ReleaseBuildIgnoresOverride)
{
  std::string const kDefault = TRAFFIC_DATA_BASE_URL;
  for (auto const * url : {"https://traffic.example.org/", "http://127.0.0.1:8000/", "http://evil.example/"})
    TEST_EQUAL(ChooseBaseUrl(url, false /* isDebugBuild */), kDefault, (url));
  TEST_EQUAL(ChooseBaseUrl("", false), kDefault, ());
  TEST_EQUAL(ChooseBaseUrl("", true), kDefault, ());
}

UNIT_TEST(TrafficInfo_DebugBuildTakesHttpsOrLocalOverride)
{
  std::string const kDefault = TRAFFIC_DATA_BASE_URL;
  for (auto const * url :
       {"https://traffic.example.org/", "https://storage.googleapis.com/bucket/", "http://127.0.0.1:8000/",
        "http://localhost:8000/", "http://10.0.2.2:8782/", "HTTP://LOCALHOST/", "http://[::1]:8000/"})
  {
    TEST(IsAcceptableTrafficServerUrl(url), (url));
    TEST_EQUAL(ChooseBaseUrl(url, true /* isDebugBuild */), url, ());
  }

  for (auto const * url :
       {"http://evil.example/", "http://192.168.1.10:8000/", "http://127.0.0.1.evil.example/",
        "http://localhost.evil.example/", "http://localhost@evil.example/", "http://evil.example@127.0.0.1/",
        "http://127.0.0.1:80@evil.example/", "http://10.0.2.20/", "http://127.0.0.1:x/", "ftp://127.0.0.1/", "https://",
        "http://", "127.0.0.1:8000/", " https://traffic.example.org/", "file:///sdcard/"})
  {
    TEST(!IsAcceptableTrafficServerUrl(url), (url));
    TEST_EQUAL(ChooseBaseUrl(url, true), kDefault, (url));
  }
}

// A search query can come from a link: what turns the layer on or chooses the server is a command in debug builds
// only, as for crowd reports.
UNIT_TEST(TrafficInfo_DebugCommands)
{
  using T = TrafficDebugCommand::Type;
  for (bool const isDebugBuild : {false, true})
  {
    TEST(ParseTrafficDebugCommand("?no-traffic-layer", isDebugBuild).m_type == T::LayerOff, (isDebugBuild));
    TEST(ParseTrafficDebugCommand("?no-traffic-server", isDebugBuild).m_type == T::ResetServer, (isDebugBuild));
    TEST(ParseTrafficDebugCommand("?traffic-server", isDebugBuild).m_type == T::ShowServer, (isDebugBuild));
    TEST(ParseTrafficDebugCommand("?traffic-sharing", isDebugBuild).m_type == T::None, (isDebugBuild));
    TEST(ParseTrafficDebugCommand("traffic-layer", isDebugBuild).m_type == T::None, (isDebugBuild));
    TEST(ParseTrafficDebugCommand("?traffic-layer ", isDebugBuild).m_type == T::None, (isDebugBuild));
  }

  TEST(ParseTrafficDebugCommand("?traffic-layer", false).m_type == T::None, ());
  TEST(ParseTrafficDebugCommand("?traffic-server:http://evil.example/", false).m_type == T::None, ());
  TEST(ParseTrafficDebugCommand("?traffic-server:https://example.org/", false).m_type == T::None, ());

  TEST(ParseTrafficDebugCommand("?traffic-layer", true).m_type == T::LayerOn, ());
  auto const set = ParseTrafficDebugCommand("?traffic-server:https://example.org/", true);
  TEST(set.m_type == T::SetServer, ());
  TEST_EQUAL(set.m_url, "https://example.org/", ());
}

UNIT_TEST(TrafficInfo_EmptyBaseUrlIsNoData)
{
  SetBaseUrl("");
  TrafficInfo info = TrafficInfo::BuildForTesting({});
  std::string etag;
  TEST(!info.ReceiveTrafficData(etag), ());
  TEST_EQUAL(info.GetAvailability(), TrafficInfo::Availability::NoData, ());
}

UNIT_TEST(TrafficInfo_404Bodies)
{
  using A = TrafficInfo::Availability;
  TEST_EQUAL(TrafficInfo::AvailabilityFor404("<html>Not Found</html>", 261115, 261115), A::NoData, ());
  TEST_EQUAL(TrafficInfo::AvailabilityFor404("", 261115, 261115), A::NoData, ());
  TEST_EQUAL(TrafficInfo::AvailabilityFor404("261201", 261115, 261201), A::ExpiredData, ());
  TEST_EQUAL(TrafficInfo::AvailabilityFor404("261301", 261115, 261201), A::ExpiredApp, ());
}

UNIT_TEST(TrafficInfo_KeysOfReasonableSizeAreRead)
{
  std::vector<TrafficInfo::RoadSegmentId> keys;
  TrafficInfo::DeserializeTrafficKeys(MakeKeysData(3 /* numFeatures */, 5 /* numSegs */), keys);
  TEST_EQUAL(keys.size(), 3 * 5 * 2, ());
  TEST_EQUAL(keys.back(), TrafficInfo::RoadSegmentId(3, 4, 1), ());
}

// A small file must not be able to make the app allocate gigabytes.
UNIT_TEST(TrafficInfo_KeysDeclaringTooManySegmentsThrow)
{
  std::vector<TrafficInfo::RoadSegmentId> keys;
  auto const data = MakeKeysData(1100 /* numFeatures */, 32768 /* numSegs */);
  TEST_LESS(data.size(), 10000, ());
  TEST(ThrowsReaderException([&] { TrafficInfo::DeserializeTrafficKeys(data, keys); }), ());
}

UNIT_TEST(TrafficInfo_KeysWithBrokenCodesThrow)
{
  std::vector<TrafficInfo::RoadSegmentId> keys;
  // One feature whose id is a gamma code with more leading zeros than any id can have.
  std::vector<uint8_t> zeros = {TrafficInfo::kLatestKeysVersion, 0x01};
  zeros.resize(zeros.size() + 16, 0x00);
  TEST(ThrowsReaderException([&] { TrafficInfo::DeserializeTrafficKeys(zeros, keys); }), ());

  // The number of features is a varint that never ends.
  std::vector<uint8_t> longVarint = {TrafficInfo::kLatestKeysVersion};
  longVarint.resize(longVarint.size() + 12, 0xFF);
  TEST(ThrowsReaderException([&] { TrafficInfo::DeserializeTrafficKeys(longVarint, keys); }), ());
}

}  // namespace traffic
