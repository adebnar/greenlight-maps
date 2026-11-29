#pragma once

#include "map/user_mark.hpp"

#include "traffic/incidents.hpp"

#include "indexer/mwm_set.hpp"

#include <cstdint>
#include <optional>
#include <string>

// An incident of the traffic layer on the map. Its texts come from the pure functions below, so that
// the wording is in data/strings/strings.txt and the rules are tested without a framework.
class TrafficIncidentMark : public UserMark
{
public:
  // The zoom from which traffic, and so the incidents, are requested.
  static int const kMinZoom;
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

// How long ago an incident was reported, in seconds since the epoch like |now|: whole minutes within a
// day, whole hours after; zero within the first minute or for a time ahead of |now|. None if not known.
std::optional<uint64_t> IncidentReportedAge(uint64_t reported, uint64_t now);

