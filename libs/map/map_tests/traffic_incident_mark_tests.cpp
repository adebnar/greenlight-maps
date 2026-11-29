#include "testing/testing.hpp"

#include "map/traffic_incident_mark.hpp"

#include <string>
#include <vector>

namespace traffic_incident_mark_tests
{
using namespace traffic;
using Effect = LaneSummary::Effect;
using Side = LaneSummary::Side;

uint8_t constexpr O = static_cast<uint8_t>(LaneState::Open);
uint8_t constexpr P = static_cast<uint8_t>(LaneState::PartlyBlocked);
uint8_t constexpr B = static_cast<uint8_t>(LaneState::Blocked);

LaneSummary Summary(Effect effect, Side side, uint8_t count, uint8_t total)
{
  LaneSummary s;
  s.m_effect = effect;
  s.m_side = side;
  s.m_count = count;
  s.m_total = total;
  return s;
}

Incident MakeIncident(std::string road, std::string heading, std::string crossStreet)
{
  Incident incident;
  incident.m_road = std::move(road);
  incident.m_heading = std::move(heading);
  incident.m_crossStreet = std::move(crossStreet);
  return incident;
}

UNIT_TEST(TrafficIncident_SymbolOfEveryKind)
{
  // Existing symbols of both themes (data/symbols/*/{light,dark}/symbols.xml).
  TEST_EQUAL(IncidentSymbol(IncidentKind::Crash), "warning-unpaved_road", ());
  TEST_EQUAL(IncidentSymbol(IncidentKind::Stall), "warning-unpaved_road", ());
  TEST_EQUAL(IncidentSymbol(IncidentKind::Roadwork), "warning-unpaved_road", ());
  TEST_EQUAL(IncidentSymbol(IncidentKind::Hazard), "warning-unpaved_road", ());
}

UNIT_TEST(TrafficIncident_TitleKeyOfEveryKind)
{
  TEST_EQUAL(IncidentTitleKey(IncidentKind::Crash), "traffic_incident_crash", ());
  TEST_EQUAL(IncidentTitleKey(IncidentKind::Stall), "traffic_incident_stall", ());
  TEST_EQUAL(IncidentTitleKey(IncidentKind::Roadwork), "traffic_incident_roadwork", ());
  TEST_EQUAL(IncidentTitleKey(IncidentKind::Hazard), "traffic_incident_hazard", ());
}

UNIT_TEST(TrafficIncident_Where)
{
  // The forms the Android, Qt and Apple string files have for "%1$@ at %2$@".
  for (std::string const at : {"%1$s at %2$s", "%1 at %2", "%1$@ at %2$@"})
  {
    TEST_EQUAL(IncidentWhere(MakeIncident("I-94", "WB", "Dale St"), at), "I-94 WB at Dale St", (at));
    TEST_EQUAL(IncidentWhere(MakeIncident("I-94", "", "Dale St"), at), "I-94 at Dale St", (at));
  }
  std::string const at = "%1 at %2";
  TEST_EQUAL(IncidentWhere(MakeIncident("I-94", "WB", ""), at), "I-94 WB", ());
  TEST_EQUAL(IncidentWhere(MakeIncident("", "WB", ""), at), "WB", ());
  TEST_EQUAL(IncidentWhere(MakeIncident("", "", "Dale St"), at), "Dale St", ());
  TEST_EQUAL(IncidentWhere(MakeIncident("", "", ""), at), "", ());
  // A translation that puts the cross street first.
  TEST_EQUAL(IncidentWhere(MakeIncident("I-94", "WB", "Dale St"), "%2$s, %1$s"), "Dale St, I-94 WB", ());
}

UNIT_TEST(TrafficIncident_FormatPlaceholders)
{
  TEST_EQUAL(FormatPlaceholders("%1 of %2", {"2", "3"}), "2 of 3", ());
  TEST_EQUAL(FormatPlaceholders("%1$s of %2$s", {"2", "3"}), "2 of 3", ());
  TEST_EQUAL(FormatPlaceholders("%1$@ of %2$@", {"2", "3"}), "2 of 3", ());
  TEST_EQUAL(FormatPlaceholders("%2$d/%1$d", {"2", "3"}), "3/2", ());
  // Text from the feed is not a format: its percent signs stay.
  TEST_EQUAL(FormatPlaceholders("%1 at %2", {"100%", "%2"}), "100% at %2", ());
  // A percent sign without a number, an escaped one, and one at the end.
  TEST_EQUAL(FormatPlaceholders("50% of %1 %% %", {"x"}), "50% of x % %", ());
}

UNIT_TEST(TrafficIncident_SummarizeLanes)
{
  TEST_EQUAL(SummarizeLanes({}), LaneSummary(), ());
  TEST_EQUAL(SummarizeLanes({O, O, O}), LaneSummary(), ());

  TEST_EQUAL(SummarizeLanes({B}), Summary(Effect::Blocked, Side::All, 1, 1), ());
  TEST_EQUAL(SummarizeLanes({B, B, B}), Summary(Effect::Blocked, Side::All, 3, 3), ());

  TEST_EQUAL(SummarizeLanes({B, O, O}), Summary(Effect::Blocked, Side::Left, 1, 3), ());
  TEST_EQUAL(SummarizeLanes({B, B, O}), Summary(Effect::Blocked, Side::Left, 2, 3), ());
  TEST_EQUAL(SummarizeLanes({O, O, B}), Summary(Effect::Blocked, Side::Right, 1, 3), ());
  TEST_EQUAL(SummarizeLanes({O, B, B}), Summary(Effect::Blocked, Side::Right, 2, 3), ());

  // Neither side: a middle lane, or lanes apart.
  TEST_EQUAL(SummarizeLanes({O, B, O}), Summary(Effect::Blocked, Side::None, 1, 3), ());
  TEST_EQUAL(SummarizeLanes({B, O, B}), Summary(Effect::Blocked, Side::None, 2, 3), ());

  // A partly blocked lane does not count as blocked, and does not end a side.
  TEST_EQUAL(SummarizeLanes({B, P, O}), Summary(Effect::Blocked, Side::Left, 1, 3), ());
  TEST_EQUAL(SummarizeLanes({P, B, P}), Summary(Effect::Blocked, Side::None, 1, 3), ());
  TEST_EQUAL(SummarizeLanes({B, B, P}), Summary(Effect::Blocked, Side::Left, 2, 3), ());

  // Only partly blocked lanes: affected.
  TEST_EQUAL(SummarizeLanes({P, O, O}), Summary(Effect::Affected, Side::None, 1, 3), ());
  TEST_EQUAL(SummarizeLanes({P, P}), Summary(Effect::Affected, Side::None, 2, 2), ());
}

UNIT_TEST(TrafficIncident_LaneSummaryKey)
{
  TEST_EQUAL(LaneSummaryKey(LaneSummary()), "", ());
  TEST_EQUAL(LaneSummaryKey(Summary(Effect::Blocked, Side::All, 3, 3)), "traffic_incident_lanes_all_blocked", ());
  TEST_EQUAL(LaneSummaryKey(Summary(Effect::Blocked, Side::Left, 1, 3)), "traffic_incident_lane_left_blocked", ());
  TEST_EQUAL(LaneSummaryKey(Summary(Effect::Blocked, Side::Left, 2, 3)), "traffic_incident_lanes_left_blocked", ());
  TEST_EQUAL(LaneSummaryKey(Summary(Effect::Blocked, Side::Right, 1, 3)), "traffic_incident_lane_right_blocked", ());
  TEST_EQUAL(LaneSummaryKey(Summary(Effect::Blocked, Side::Right, 2, 3)), "traffic_incident_lanes_right_blocked", ());
  TEST_EQUAL(LaneSummaryKey(Summary(Effect::Blocked, Side::None, 1, 3)), "traffic_incident_lanes_blocked", ());
  TEST_EQUAL(LaneSummaryKey(Summary(Effect::Affected, Side::None, 1, 3)), "traffic_incident_lanes_affected", ());
}

UNIT_TEST(TrafficIncident_FormatLaneSummary)
{
  // The count is the first placeholder, the number of lanes the second; a string may use either or none.
  TEST_EQUAL(FormatLaneSummary(Summary(Effect::Blocked, Side::None, 2, 3), "%1$s of %2$s lanes blocked"),
             "2 of 3 lanes blocked", ());
  TEST_EQUAL(FormatLaneSummary(Summary(Effect::Blocked, Side::Right, 2, 3), "Right %1 lanes blocked"),
             "Right 2 lanes blocked", ());
  TEST_EQUAL(FormatLaneSummary(Summary(Effect::Blocked, Side::All, 3, 3), "All lanes blocked"), "All lanes blocked",
             ());
  TEST_EQUAL(FormatLaneSummary(LaneSummary(), "unused"), "", ());
}

UNIT_TEST(TrafficIncident_ReportedAge)
{
  uint64_t constexpr kNow = 1'800'000'000;
  TEST(!IncidentReportedAge(0, kNow), ("Not known"));
  TEST_EQUAL(IncidentReportedAge(kNow, kNow), 0, ());
  TEST_EQUAL(IncidentReportedAge(kNow - 59, kNow), 0, ());
  // A clock of the device behind the server's.
  TEST_EQUAL(IncidentReportedAge(kNow + 300, kNow), 0, ());
  // Whole minutes within a day, whole hours after.
  TEST_EQUAL(IncidentReportedAge(kNow - 25 * 60 - 59, kNow), 25 * 60, ());
  TEST_EQUAL(IncidentReportedAge(kNow - (3 * 3600 + 5 * 60 + 7), kNow), 3 * 3600 + 5 * 60, ());
  TEST_EQUAL(IncidentReportedAge(kNow - (50 * 3600 + 5 * 60), kNow), 50 * 3600, ());
}
}  // namespace traffic_incident_mark_tests
