#pragma once

#include "map/user_mark.hpp"

#include "drape_frontend/traffic_generator.hpp"

#include "traffic/incidents.hpp"

#include "indexer/mwm_set.hpp"

#include <cstdint>
#include <initializer_list>
#include <optional>
#include <string>
#include <string_view>
#include <vector>

// An incident of the traffic layer on the map. Its texts come from the pure functions below, so that
// the wording is in data/strings/strings.txt and the rules are tested without a framework.
class TrafficIncidentMark : public UserMark
{
public:
  // The zoom from which traffic, and so the incidents, are requested.
  static int constexpr kMinZoom = df::kRoadClass0ZoomLevel;
  static uint16_t constexpr kPriority = static_cast<uint16_t>(Priority::TrafficIncident);

  explicit TrafficIncidentMark(m2::PointD const & ptOrg);

  void SetIncident(MwmSet::MwmId const & mwmId, traffic::Incident const & incident);
  MwmSet::MwmId const & GetMwmId() const { return m_mwmId; }
  traffic::Incident const & GetIncident() const { return m_incident; }

  bool SymbolIsPOI() const override { return true; }
  dp::Anchor GetAnchor() const override { return dp::Anchor::Bottom; }
  df::DepthLayer GetDepthLayer() const override { return df::DepthLayer::RoutingBottomMarkLayer; }
  // A mark of the special mode, so that the map's labels and icons do not hide it, with the lowest priority among
  // them: route points, speed cameras and road warnings win over it.
  uint16_t GetPriority() const override { return kPriority; }
  df::SpecialDisplacement GetDisplacement() const override { return df::SpecialDisplacement::SpecialModeUserMark; }
  int GetMinZoom() const override { return kMinZoom; }
  drape_ptr<SymbolNameZoomInfo> GetSymbolNames() const override;

private:
  MwmSet::MwmId m_mwmId;
  traffic::Incident m_incident;
};

// The symbol of an incident: one that both themes have, no art of its own.
std::string IncidentSymbol(traffic::IncidentKind kind);
// The key of the name of the kind in strings.txt.
std::string IncidentTitleKey(traffic::IncidentKind kind);
// Road and direction, and the cross street through |atFormat| ("%1$@ at %2$@" localized), e.g.
// "I-94 WB at Dale St"; empty if the feed named none of them.
std::string IncidentWhere(traffic::Incident const & incident, std::string const & atFormat);

// What the lanes of an incident say, as data; the wording is a string of strings.txt.
struct LaneSummary
{
  enum class Effect : uint8_t
  {
    // No lane known to be affected.
    None,
    // m_count lanes are blocked.
    Blocked,
    // m_count lanes are partly blocked and none blocked, or no lane is open (Side::All) though not all are blocked.
    Affected,
  };
  // Where the blocked lanes are, if they are next to each other at an edge of the road.
  enum class Side : uint8_t
  {
    None,
    Left,
    Right,
    All,
  };

  bool operator==(LaneSummary const & o) const = default;

  Effect m_effect = Effect::None;
  Side m_side = Side::None;
  uint8_t m_count = 0;
  // The number of travel lanes.
  uint8_t m_total = 0;
};

// |lanes| are traffic::LaneState per travel lane from the left, as in traffic::Incident::m_lanes.
LaneSummary SummarizeLanes(std::vector<uint8_t> const & lanes);
// The key in strings.txt of the wording of |summary|; empty for Effect::None.
std::string LaneSummaryKey(LaneSummary const & summary);
// |format| is the localized string of LaneSummaryKey(): %1 is the count, %2 the number of lanes.
std::string FormatLaneSummary(LaneSummary const & summary, std::string const & format);

// How long ago an incident was reported, in seconds since the epoch like |now|: whole minutes within a
// day, whole hours after; zero within the first minute or for a time ahead of |now|. None if not known.
std::optional<uint64_t> IncidentReportedAge(uint64_t reported, uint64_t now);

// Puts |args| into the numbered placeholders of a string of strings.txt in the form each platform's
// file has it: %1$s (Android), %1 (Qt), %1$@ (Apple), %1$d. Everything else is copied, the args too.
std::string FormatPlaceholders(std::string_view format, std::initializer_list<std::string_view> args);

std::string DebugPrint(LaneSummary const & summary);
