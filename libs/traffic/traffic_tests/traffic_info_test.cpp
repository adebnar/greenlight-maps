#include "testing/testing.hpp"

#include "traffic/speed_groups.hpp"
#include "traffic/traffic_info.hpp"

#include "platform/local_country_file.hpp"
#include "platform/platform_tests_support/writable_dir_changer.hpp"

#include "indexer/mwm_set.hpp"

#include "coding/bit_streams.hpp"
#include "coding/elias_coder.hpp"
#include "coding/reader.hpp"
#include "coding/varint.hpp"
#include "coding/write_to_sink.hpp"
#include "coding/writer.hpp"

#include <algorithm>
#include <cstdint>
#include <memory>
#include <string>
#include <vector>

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
  TrafficInfo::Coloring coloring = {
      {TrafficInfo::RoadSegmentId(0, 0, 0), SpeedGroup::G0},

      {TrafficInfo::RoadSegmentId(1, 0, 0), SpeedGroup::G1},
      {TrafficInfo::RoadSegmentId(1, 0, 1), SpeedGroup::G3},

      {TrafficInfo::RoadSegmentId(5, 0, 0), SpeedGroup::G2},
      {TrafficInfo::RoadSegmentId(5, 0, 1), SpeedGroup::G2},
      {TrafficInfo::RoadSegmentId(5, 1, 0), SpeedGroup::G2},
      {TrafficInfo::RoadSegmentId(5, 1, 1), SpeedGroup::G5},

      {TrafficInfo::RoadSegmentId(4294967295, 0, 0), SpeedGroup::TempBlock},
  };

  std::vector<TrafficInfo::RoadSegmentId> keys;
  std::vector<TrafficValue> values;
  for (auto const & kv : coloring)
  {
    keys.push_back(kv.first);
    values.push_back({kv.second, Provenance::Official});
  }

  {
    std::vector<uint8_t> buf;
    TrafficInfo::SerializeTrafficKeys(keys, buf);

    std::vector<TrafficInfo::RoadSegmentId> deserializedKeys;
    TrafficInfo::DeserializeTrafficKeys(buf, deserializedKeys);

    TEST(is_sorted(keys.begin(), keys.end()), ());
    TEST(is_sorted(deserializedKeys.begin(), deserializedKeys.end()), ());
    TEST_EQUAL(keys, deserializedKeys, ());
  }

  {
    std::vector<uint8_t> buf;
    TrafficInfo::SerializeTrafficValues(values, buf);

    std::vector<TrafficValue> deserializedValues;
    TrafficInfo::DeserializeTrafficValues(buf, deserializedValues);
    TEST_EQUAL(values, deserializedValues, ());
  }
}

UNIT_TEST(TrafficInfo_UpdateTrafficData)
{
  std::vector<TrafficInfo::RoadSegmentId> const keys = {
      TrafficInfo::RoadSegmentId(0, 0, 0),

      TrafficInfo::RoadSegmentId(1, 0, 0),
      TrafficInfo::RoadSegmentId(1, 0, 1),
  };

  std::vector<TrafficValue> const values1 = {
      {SpeedGroup::G1, Provenance::Official},
      {SpeedGroup::G2, Provenance::Crowd},
      {SpeedGroup::G3, Provenance::Official},
  };

  std::vector<TrafficValue> const values2 = {
      {SpeedGroup::G4, Provenance::Crowd},
      {SpeedGroup::G5, Provenance::Official},
      {SpeedGroup::Unknown, Provenance::Crowd},
  };

  TrafficInfo info;
  info.SetTrafficKeysForTesting(keys);

  TEST(info.UpdateTrafficData(values1), ());
  for (size_t i = 0; i < keys.size(); ++i)
    TEST_EQUAL(info.GetSpeedGroup(keys[i]), values1[i].m_group, ());
  TEST(!info.IsCrowdSourced(keys[0]), ());
  TEST(info.IsCrowdSourced(keys[1]), ());
  TEST(!info.IsCrowdSourced(keys[2]), ());

  TEST(info.UpdateTrafficData(values2), ());
  for (size_t i = 0; i < keys.size(); ++i)
    TEST_EQUAL(info.GetSpeedGroup(keys[i]), values2[i].m_group, ());
  TEST(info.IsCrowdSourced(keys[0]), ());
  TEST(!info.IsCrowdSourced(keys[1]), ());
  // A segment without a known speed group carries no provenance.
  TEST(!info.IsCrowdSourced(keys[2]), ());
}

UNIT_TEST(TrafficInfo_ValuesV1_RoundTrip)
{
  std::vector<TrafficValue> const values = {{SpeedGroup::G0, Provenance::Official},
                                            {SpeedGroup::G3, Provenance::Crowd},
                                            {SpeedGroup::TempBlock, Provenance::Official},
                                            {SpeedGroup::Unknown, Provenance::Official},
                                            {SpeedGroup::G5, Provenance::Crowd}};
  std::vector<uint8_t> buf;
  TrafficInfo::SerializeTrafficValues(values, buf);
  std::vector<TrafficValue> out;
  TrafficInfo::DeserializeTrafficValues(buf, out);
  TEST_EQUAL(values, out, ());
}

UNIT_TEST(TrafficInfo_BadValuesThrow)
{
  std::vector<TrafficValue> out;
  std::string const html = "<html>Sign in to Wi-Fi</html>";
  TEST(ThrowsReaderException([&] { TrafficInfo::DeserializeTrafficValues({html.begin(), html.end()}, out); }), ());
  TEST(ThrowsReaderException([&] { TrafficInfo::DeserializeTrafficValues({}, out); }), ());

  std::vector<uint8_t> good;
  TrafficInfo::SerializeTrafficValues(std::vector<TrafficValue>(1000, {SpeedGroup::G2, Provenance::Crowd}), good);
  std::vector<uint8_t> truncated(good.begin(), good.begin() + good.size() / 2);
  TEST(ThrowsReaderException([&] { TrafficInfo::DeserializeTrafficValues(truncated, out); }), ());
}

UNIT_TEST(TrafficInfo_ValuesOfOtherVersionThrow)
{
  // A valid zlib stream with the version byte of the previous format.
  std::vector<uint8_t> good;
  TrafficInfo::SerializeTrafficValues({{SpeedGroup::G2, Provenance::Official}}, good);
  std::vector<uint8_t> v0;
  TrafficInfo::SerializeTrafficValuesForTesting(0 /* version */, {{SpeedGroup::G2, Provenance::Official}}, v0);
  std::vector<TrafficValue> out;
  TEST(ThrowsReaderException([&] { TrafficInfo::DeserializeTrafficValues(v0, out); }), ());
}

UNIT_TEST(TrafficInfo_ValuesCountLargerThanPayloadThrows)
{
  // Claims 2^31 values but carries one: must be rejected before allocating.
  std::vector<uint8_t> buf;
  TrafficInfo::SerializeTrafficValuesForTesting(TrafficInfo::kLatestValuesVersion,
                                                {{SpeedGroup::G2, Provenance::Official}}, buf,
                                                uint64_t{1} << 31 /* declaredCount */);
  std::vector<TrafficValue> out;
  TEST(ThrowsReaderException([&] { TrafficInfo::DeserializeTrafficValues(buf, out); }), ());
}

UNIT_TEST(TrafficInfo_BadKeysThrow)
{
  std::vector<TrafficInfo::RoadSegmentId> out;
  TEST(ThrowsReaderException([&] { TrafficInfo::DeserializeTrafficKeys({0x7F, 0x01, 0x02}, out); }), ());
  TEST(ThrowsReaderException([&] { TrafficInfo::DeserializeTrafficKeys({}, out); }), ());
  // Version 0, then a feature count far beyond what three bytes can hold.
  TEST(ThrowsReaderException([&] { TrafficInfo::DeserializeTrafficKeys({0x00, 0xFF, 0xFF, 0xFF, 0x7F, 0x00}, out); }), ());
}

UNIT_TEST(TrafficInfo_CountMismatchIsNoData)
{
  TrafficInfo info;
  info.SetTrafficKeysForTesting({TrafficInfo::RoadSegmentId(1, 0, 0), TrafficInfo::RoadSegmentId(1, 1, 0)});
  TEST(info.UpdateTrafficData(std::vector<TrafficValue>(2, {SpeedGroup::G1, Provenance::Crowd})), ());
  TEST(!info.UpdateTrafficData(std::vector<TrafficValue>(3)), ());
  TEST_EQUAL(info.GetAvailability(), TrafficInfo::Availability::NoData, ());
  TEST(info.GetColoring().empty(), ());
  TEST(!info.IsCrowdSourced(TrafficInfo::RoadSegmentId(1, 0, 0)), ());
}
UNIT_TEST(TrafficInfo_MakeRemoteURL)
{
  TEST_EQUAL(TrafficInfo::MakeRemoteURL("http://h/t/", "US_Minnesota_Minneapolis", 261115),
             "http://h/t/261115/US_Minnesota_Minneapolis.traffic", ());
  TEST_EQUAL(TrafficInfo::MakeRemoteURL("http://h/t/", "Cote d'Ivoire", 261115),
             "http://h/t/261115/Cote%20d%27Ivoire.traffic", ());
  TEST_EQUAL(TrafficInfo::MakeRemoteURL("", "US_Minnesota_Minneapolis", 261115), "", ());
}

UNIT_TEST(TrafficInfo_BaseUrlOverride)
{
  SetBaseUrl("http://127.0.0.1:8000/");
  TEST_EQUAL(GetBaseUrl(), "http://127.0.0.1:8000/", ());
  SetBaseUrl("");
  TEST_EQUAL(GetBaseUrl(), std::string(TRAFFIC_DATA_BASE_URL), ());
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

UNIT_TEST(TrafficKeysCache_KeepsMostRecentlyUsed)
{
  using Keys = std::vector<TrafficInfo::RoadSegmentId>;
  auto const make = [](uint32_t fid) { return std::make_shared<Keys const>(Keys{TrafficInfo::RoadSegmentId(fid, 0, 0)}); };

  TrafficKeysCache cache(2 /* capacity */);
  TEST(!cache.Get("A", 261110), ());

  cache.Put("A", 261110, make(1));
  cache.Put("B", 261110, make(2));
  TEST_EQUAL(cache.Get("A", 261110)->front().GetFid(), 1, ());

  // B is the least recently used entry now.
  cache.Put("C", 261110, make(3));
  TEST(!cache.Get("B", 261110), ());
  TEST_EQUAL(cache.Get("A", 261110)->front().GetFid(), 1, ());
  TEST_EQUAL(cache.Get("C", 261110)->front().GetFid(), 3, ());

  // The keys of another version of the same region are different keys.
  TEST(!cache.Get("A", 261201), ());

  cache.Clear();
  TEST(!cache.Get("A", 261110), ());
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

UNIT_TEST(TrafficInfo_TooManyValuesThrow)
{
  std::vector<uint8_t> data;
  TrafficInfo::SerializeTrafficValues(std::vector<TrafficValue>(TrafficInfo::kMaxKeysCount + 2), data);
  std::vector<TrafficValue> values;
  TEST(ThrowsReaderException([&] { TrafficInfo::DeserializeTrafficValues(data, values); }), ());
}

UNIT_TEST(TrafficInfo_ValuesWithoutKeysAreNoData)
{
  TrafficInfo info;
  TEST(!info.UpdateTrafficData({}), ());
  TEST_EQUAL(info.GetAvailability(), TrafficInfo::Availability::NoData, ());
}

// The ETag of a response is kept only if the response was used: a later
// "not modified" answer must mean that the traffic on the map is still valid.
UNIT_TEST(TrafficInfo_ETagIsKeptOnlyForUsedValues)
{
  TrafficInfo info;
  info.SetTrafficKeysForTesting({TrafficInfo::RoadSegmentId(1, 0, 0), TrafficInfo::RoadSegmentId(1, 1, 0)});

  std::string etag = "old";
  TEST(!info.CommitValues(std::vector<TrafficValue>(3), "mismatched", etag), ());
  TEST_EQUAL(etag, "old", ());

  TEST(info.CommitValues(std::vector<TrafficValue>(2, {SpeedGroup::G1, Provenance::Official}), "new", etag), ());
  TEST_EQUAL(etag, "new", ());
}

UNIT_TEST(TrafficKeysCache_Remove)
{
  using Keys = std::vector<TrafficInfo::RoadSegmentId>;
  TrafficKeysCache cache(2 /* capacity */);
  cache.Put("A", 261110, std::make_shared<Keys const>());
  cache.Put("B", 261110, std::make_shared<Keys const>());
  cache.Remove("A", 261110);
  TEST(!cache.Get("A", 261110), ());
  TEST(cache.Get("B", 261110), ());
  cache.Remove("A", 261110);
}
}  // namespace traffic
