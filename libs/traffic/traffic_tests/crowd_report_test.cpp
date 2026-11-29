#include "testing/testing.hpp"

#include "traffic/crowd_report.hpp"
#include "traffic/speed_groups.hpp"
#include "traffic/traffic_info.hpp"

#include "indexer/classificator.hpp"
#include "indexer/classificator_loader.hpp"
#include "indexer/feature_data.hpp"

#include <initializer_list>
#include <locale>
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

// A region name is a file name of the maps, but whatever it holds the body stays valid JSON.
UNIT_TEST(CrowdReport_JsonEscapesControlCharacters)
{
  CrowdReport report;
  report.m_region = std::string(
      "a\nb\tc\x01"
      "d\x1f\x7f\0e",
      11);
  auto const json = ToJson(report);
  TEST(json.starts_with(R"({"r":"a\u000ab\u0009c\u0001d\u001f\u007f\u0000e",)"), (json));
}

// A global locale that groups digits must not reach the JSON: 261,110 would be a body the server cannot parse.
UNIT_TEST(CrowdReport_JsonIgnoresGlobalLocale)
{
  struct Grouping : std::numpunct<char>
  {
    char do_thousands_sep() const override { return ','; }
    std::string do_grouping() const override { return "\3"; }
  };

  CrowdReport report;
  report.m_region = "US_Test";
  report.m_mapVersion = 261110;
  report.m_featureId = 48213;
  report.m_time = 1795881600;
  auto const previous = std::locale::global(std::locale(std::locale::classic(), new Grouping));
  auto const json = ToJson(report);
  std::locale::global(previous);
  TEST_EQUAL(json, R"({"r":"US_Test","v":261110,"f":48213,"a":0,"b":0,"d":0,"g":5,"t":1795881600})", ());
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

// A search query can come from a link: what turns sharing on or chooses the server is a command in debug builds only.
UNIT_TEST(CrowdReport_DebugCommands)
{
  using T = ReportDebugCommand::Type;
  for (bool const isDebugBuild : {false, true})
  {
    TEST(ParseReportDebugCommand("?no-traffic-sharing", isDebugBuild).m_type == T::SharingOff, (isDebugBuild));
    TEST(ParseReportDebugCommand("?no-traffic-report-server", isDebugBuild).m_type == T::ResetServer, (isDebugBuild));
    TEST(ParseReportDebugCommand("?traffic-layer", isDebugBuild).m_type == T::None, (isDebugBuild));
    TEST(ParseReportDebugCommand("traffic-sharing", isDebugBuild).m_type == T::None, (isDebugBuild));
    TEST(ParseReportDebugCommand("?traffic-sharing ", isDebugBuild).m_type == T::None, (isDebugBuild));
  }

  TEST(ParseReportDebugCommand("?traffic-sharing", false).m_type == T::None, ());
  TEST(ParseReportDebugCommand("?traffic-report-server:https://example.org/", false).m_type == T::None, ());

  TEST(ParseReportDebugCommand("?traffic-sharing", true).m_type == T::SharingOn, ());
  auto const set = ParseReportDebugCommand("?traffic-report-server:https://example.org/", true);
  TEST(set.m_type == T::SetServer, ());
  TEST_EQUAL(set.m_url, "https://example.org/", ());
}

UNIT_TEST(CrowdReport_AcceptableUrl)
{
  for (bool const allowCleartext : {false, true})
  {
    TEST(IsAcceptableReportUrl("https://reports.example.org/", allowCleartext), ());
    TEST(!IsAcceptableReportUrl("", allowCleartext), ());
    TEST(!IsAcceptableReportUrl("ftp://reports.example.org/", allowCleartext), ());
    TEST(!IsAcceptableReportUrl("reports.example.org/", allowCleartext), ());
    TEST(!IsAcceptableReportUrl("https://", allowCleartext), ());
    TEST(!IsAcceptableReportUrl(" https://reports.example.org/", allowCleartext), ());
  }
  TEST(!IsAcceptableReportUrl("http://10.0.2.2:8790/", false), ());
  TEST(IsAcceptableReportUrl("http://10.0.2.2:8790/", true), ());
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
    TEST(IsReportableRoad(t), (highway));
  }
  for (auto const * highway : {"primary", "secondary", "motorway_link", "trunk_link", "primary_link", "secondary_link"})
  {
    auto const t = types({"highway", highway});
    TEST(!IsReportableRoad(t), (highway));
  }
  for (auto const * highway : {"tertiary", "residential", "service"})
  {
    auto const t = types({"highway", highway});
    TEST(!IsReportableRoad(t), (highway));
  }
}
}  // namespace crowd_report_test
