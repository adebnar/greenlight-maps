#include "testing/testing.hpp"

#include "traffic/crowd_report.hpp"
#include "traffic/speed_groups.hpp"
#include "traffic/traffic_info.hpp"

#include "indexer/classificator.hpp"
#include "indexer/classificator_loader.hpp"
#include "indexer/feature_data.hpp"

#include <initializer_list>
#include <string>

namespace crowd_report_test
{
using namespace traffic;

UNIT_TEST(CrowdReport_Json)
{
  CrowdReport report;
  report.m_region = "US_Minnesota_Minneapolis";
  report.m_mapVersion = 261110;
  report.m_featureId = 48213;
  report.m_firstSegment = 4;
  report.m_lastSegment = 9;
  report.m_direction = TrafficInfo::RoadSegmentId::kForwardDirection;
  report.m_group = SpeedGroup::G1;
  report.m_time = 1795881600;
  TEST_EQUAL(ToJson(report),
             R"({"r":"US_Minnesota_Minneapolis","v":261110,"f":48213,"a":4,"b":9,"d":0,"g":1,"t":1795881600})", ());

  report.m_region = "a\"b\\c";
  report.m_direction = TrafficInfo::RoadSegmentId::kReverseDirection;
  TEST_EQUAL(ToJson(report), R"({"r":"a\"b\\c","v":261110,"f":48213,"a":4,"b":9,"d":1,"g":1,"t":1795881600})", ());
}

UNIT_TEST(CrowdReport_RoundTime)
{
  TEST_EQUAL(RoundReportTime(1795881884), 1795881600, ());
  TEST_EQUAL(RoundReportTime(1795881600), 1795881600, ());
  TEST_EQUAL(RoundReportTime(1795881599), 1795881300, ());
}

UNIT_TEST(CrowdReport_IsReportDue)
{
  using G = SpeedGroup;
  auto const all = {G::G0, G::G1, G::G2, G::G3, G::G4, G::G5};

  // Shown as a slowdown (or nothing): the stretch must be at least two groups worse.
  for (G shown : {G::Unknown, G::G5})
    for (G observed : all)
      TEST_EQUAL(IsReportDue(observed, shown), observed <= G::G3, (observed, shown));
  for (G observed : all)
    TEST_EQUAL(IsReportDue(observed, G::G4), observed <= G::G2, (observed));

  // Shown as G0..G3: any observation confirms or clears it.
  for (G shown : {G::G0, G::G1, G::G2, G::G3})
    for (G observed : all)
      TEST(IsReportDue(observed, shown), (observed, shown));

  for (G observed : all)
    TEST(!IsReportDue(observed, G::TempBlock), (observed));
  for (G shown : {G::G0, G::G1, G::G2, G::G3, G::G4, G::G5, G::TempBlock, G::Unknown})
  {
    TEST(!IsReportDue(G::TempBlock, shown), (shown));
    TEST(!IsReportDue(G::Unknown, shown), (shown));
  }
}

UNIT_TEST(CrowdReport_Roads)
{
  classificator::Load();
  auto const types = [](std::initializer_list<char const *> path)
  {
    feature::TypesHolder holder(feature::GeomType::Line);
    holder.Add(classif().GetTypeByPath(path));
    return holder;
  };

  for (auto const * highway : {"motorway", "trunk"})
  {
    auto const t = types({"highway", highway});
    TEST(IsTrafficRoad(t), (highway));
    TEST(IsReportableRoad(t), (highway));
  }
  for (auto const * highway : {"primary", "secondary", "motorway_link", "trunk_link", "primary_link", "secondary_link"})
  {
    auto const t = types({"highway", highway});
    TEST(IsTrafficRoad(t), (highway));
    TEST(!IsReportableRoad(t), (highway));
  }
  for (auto const * highway : {"tertiary", "residential", "service"})
  {
    auto const t = types({"highway", highway});
    TEST(!IsTrafficRoad(t), (highway));
    TEST(!IsReportableRoad(t), (highway));
  }
}
}  // namespace crowd_report_test
