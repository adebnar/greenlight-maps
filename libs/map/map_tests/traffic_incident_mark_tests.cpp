#include "testing/testing.hpp"

#include "map/traffic_incident_mark.hpp"

#include "drape_frontend/traffic_generator.hpp"

#include "drape/overlay_handle.hpp"

#include "indexer/drawing_rule_def.hpp"

#include "platform/localization.hpp"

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
  TEST_EQUAL(platform::FormatPlaceholders("%1 of %2", {"2", "3"}), "2 of 3", ());
  TEST_EQUAL(platform::FormatPlaceholders("%1$s of %2$s", {"2", "3"}), "2 of 3", ());
  TEST_EQUAL(platform::FormatPlaceholders("%1$@ of %2$@", {"2", "3"}), "2 of 3", ());
  TEST_EQUAL(platform::FormatPlaceholders("%2$d/%1$d", {"2", "3"}), "3/2", ());
  // Text from the feed is not a format: its percent signs stay.
  TEST_EQUAL(platform::FormatPlaceholders("%1 at %2", {"100%", "%2"}), "100% at %2", ());
  // A percent sign without a number, an escaped one, and one at the end.
  TEST_EQUAL(platform::FormatPlaceholders("50% of %1 %% %", {"x"}), "50% of x % %", ());
  // More placeholders than arguments: the others stay as they are.
  TEST_EQUAL(platform::FormatPlaceholders("%1 of %2", {"2"}), "2 of %2", ());
  TEST_EQUAL(platform::FormatPlaceholders("%2$s of %3$s", {"2"}), "%2$s of %3$s", ());
  // A placeholder cut off after the dollar sign at the end.
  TEST_EQUAL(platform::FormatPlaceholders("x %1$", {"a"}), "x a$", ());
  TEST_EQUAL(platform::FormatPlaceholders("x %1$q", {"a"}), "x a$q", ());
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

  // With an open lane left, a partly blocked lane does not count as blocked and does not end a side.
  TEST_EQUAL(SummarizeLanes({B, P, O}), Summary(Effect::Blocked, Side::Left, 1, 3), ());
  TEST_EQUAL(SummarizeLanes({O, P, B}), Summary(Effect::Blocked, Side::Right, 1, 3), ());
  TEST_EQUAL(SummarizeLanes({P, B, O, P}), Summary(Effect::Blocked, Side::None, 1, 4), ());

  // No lane open, not all blocked: all are affected, which "2 of 3 lanes blocked" would understate.
  TEST_EQUAL(SummarizeLanes({B, B, P}), Summary(Effect::Affected, Side::All, 3, 3), ());
  TEST_EQUAL(SummarizeLanes({P, B, P}), Summary(Effect::Affected, Side::All, 3, 3), ());
  TEST_EQUAL(SummarizeLanes({P, P}), Summary(Effect::Affected, Side::All, 2, 2), ());
  TEST_EQUAL(SummarizeLanes({P}), Summary(Effect::Affected, Side::All, 1, 1), ());

  // Only partly blocked lanes and an open one: affected.
  TEST_EQUAL(SummarizeLanes({P, O, O}), Summary(Effect::Affected, Side::None, 1, 3), ());
  TEST_EQUAL(SummarizeLanes({P, P, O}), Summary(Effect::Affected, Side::None, 2, 3), ());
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
  TEST_EQUAL(LaneSummaryKey(Summary(Effect::Affected, Side::All, 3, 3)), "traffic_incident_lanes_all_affected", ());
}

UNIT_TEST(TrafficIncident_ShownWhereTrafficIs)
{
  // Traffic, and so incidents, are requested from this zoom on (TrafficManager::UpdateViewport()).
  TEST_EQUAL(TrafficIncidentMark::kMinZoom, df::kRoadClass0ZoomLevel, ());
}

UNIT_TEST(TrafficIncident_BelowRouteMarksAboveTheMap)
{
  // A mark of the special mode like the route marks, with the lowest priority among them but the plain marks'.
  TEST_GREATER(TrafficIncidentMark::kPriority, static_cast<uint16_t>(UserMark::Priority::Default), ());
  auto const incident = dp::CalculateSpecialModeUserMarkPriority(TrafficIncidentMark::kPriority);
  using enum UserMark::Priority;
  for (auto const p : {RouteStart, RouteFinish, RouteIntermediateA, RouteIntermediateC, TransitStop, SpeedCamera,
                       RoadWarning, RoadWarningFirstDirty, RoadWarningFirstExpertTrail})
  {
    TEST_LESS(incident, dp::CalculateSpecialModeUserMarkPriority(static_cast<uint16_t>(p)), (static_cast<int>(p)));
  }
  // Above every feature of the map: a pin must not be hidden by a shop or a street name next to it.
  TEST_GREATER(incident, dp::CalculateOverlayPriority(0xFF, drule::kOverlaysMaxPriority - 1), ());
}
}  // namespace traffic_incident_mark_tests
