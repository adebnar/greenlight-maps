#include "map/traffic_incident_mark.hpp"

#include "drape_frontend/traffic_generator.hpp"

#include "platform/localization.hpp"

#include "base/assert.hpp"

int const TrafficIncidentMark::kMinZoom = df::kRoadClass0ZoomLevel;

TrafficIncidentMark::TrafficIncidentMark(m2::PointD const & ptOrg) : UserMark(ptOrg, Type::TRAFFIC_INCIDENT) {}

void TrafficIncidentMark::SetIncident(MwmSet::MwmId const & mwmId, traffic::Incident const & incident)
{
  SetDirty();
  m_mwmId = mwmId;
  m_incident = incident;
}

drape_ptr<df::UserPointMark::SymbolNameZoomInfo> TrafficIncidentMark::GetSymbolNames() const
{
  auto symbol = make_unique_dp<SymbolNameZoomInfo>();
  symbol->emplace(kMinZoom, IncidentSymbol(m_incident.m_kind));
  return symbol;
}

std::string IncidentSymbol(traffic::IncidentKind kind)
{
  // The red pin with "!" of the route warnings: it reads as a warning in both themes and is not taken
  // for a place of the map, as car-repair-m or crane-m would be. The place page names the kind.
  switch (kind)
  {
    using enum traffic::IncidentKind;
  case Crash:
  case Stall:
  case Roadwork:
  case Hazard: return "warning-unpaved_road";
  }
  UNREACHABLE();
}

std::string IncidentTitleKey(traffic::IncidentKind kind)
{
  switch (kind)
  {
    using enum traffic::IncidentKind;
  case Crash: return "traffic_incident_crash";
  case Stall: return "traffic_incident_stall";
  case Roadwork: return "traffic_incident_roadwork";
  case Hazard: return "traffic_incident_hazard";
  }
  UNREACHABLE();
}

std::string IncidentWhere(traffic::Incident const & incident, std::string const & atFormat)
{
  std::string road = incident.m_road;
  if (!road.empty() && !incident.m_heading.empty())
    road += ' ';
  road += incident.m_heading;

  if (road.empty())
    return incident.m_crossStreet;
  if (incident.m_crossStreet.empty())
    return road;
  return platform::FormatPlaceholders(atFormat, {road, incident.m_crossStreet});
}

std::optional<uint64_t> IncidentReportedAge(uint64_t reported, uint64_t now)
{
  if (reported == 0)
    return std::nullopt;
  if (reported >= now)
    return 0;

  uint64_t constexpr kMinute = 60;
  uint64_t constexpr kHour = 60 * kMinute;
  uint64_t constexpr kDay = 24 * kHour;
  auto const age = now - reported;
  auto const unit = age < kDay ? kMinute : kHour;
  return age / unit * unit;
}
