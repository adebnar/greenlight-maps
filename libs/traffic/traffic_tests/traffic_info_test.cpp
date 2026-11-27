#include "testing/testing.hpp"

#include "traffic/speed_groups.hpp"
#include "traffic/traffic_info.hpp"

#include "platform/local_country_file.hpp"
#include "platform/platform_tests_support/writable_dir_changer.hpp"

#include "indexer/mwm_set.hpp"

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
  std::vector<SpeedGroup> values;
  for (auto const & kv : coloring)
  {
    keys.push_back(kv.first);
    values.push_back(kv.second);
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

    std::vector<SpeedGroup> deserializedValues;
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

  std::vector<SpeedGroup> const values1 = {
      SpeedGroup::G1,
      SpeedGroup::G2,
      SpeedGroup::G3,
  };

  std::vector<SpeedGroup> const values2 = {
      SpeedGroup::G4,
      SpeedGroup::G5,
      SpeedGroup::Unknown,
  };

  TrafficInfo info;
  info.SetTrafficKeysForTesting(keys);

  TEST(info.UpdateTrafficData(values1), ());
  for (size_t i = 0; i < keys.size(); ++i)
    TEST_EQUAL(info.GetSpeedGroup(keys[i]), values1[i], ());

  TEST(info.UpdateTrafficData(values2), ());
  for (size_t i = 0; i < keys.size(); ++i)
    TEST_EQUAL(info.GetSpeedGroup(keys[i]), values2[i], ());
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
}  // namespace traffic
