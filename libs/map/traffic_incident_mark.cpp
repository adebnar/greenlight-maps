#include "map/traffic_incident_mark.hpp"

#include "base/assert.hpp"

#include <algorithm>
#include <sstream>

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
  return FormatPlaceholders(atFormat, {road, incident.m_crossStreet});
}

LaneSummary SummarizeLanes(std::vector<uint8_t> const & lanes)
{
  auto const isBlocked = [](uint8_t lane) { return lane == static_cast<uint8_t>(traffic::LaneState::Blocked); };
  auto const isPartly = [](uint8_t lane) { return lane == static_cast<uint8_t>(traffic::LaneState::PartlyBlocked); };
  auto const blocked = static_cast<size_t>(std::count_if(lanes.begin(), lanes.end(), isBlocked));
  auto const partly = static_cast<size_t>(std::count_if(lanes.begin(), lanes.end(), isPartly));

  LaneSummary summary;
  if (blocked == 0 && partly == 0)
    return summary;

  ASSERT_LESS_OR_EQUAL(lanes.size(), traffic::kMaxIncidentLanes, ());
  summary.m_total = static_cast<uint8_t>(lanes.size());
  // No lane open: naming only the blocked ones would understate it.
  if (blocked + partly == lanes.size() && blocked != lanes.size())
  {
    summary.m_effect = LaneSummary::Effect::Affected;
    summary.m_side = LaneSummary::Side::All;
    summary.m_count = summary.m_total;
    return summary;
  }
  if (blocked == 0)
  {
    summary.m_effect = LaneSummary::Effect::Affected;
    summary.m_count = static_cast<uint8_t>(partly);
    return summary;
  }

  summary.m_effect = LaneSummary::Effect::Blocked;
  summary.m_count = static_cast<uint8_t>(blocked);
  if (blocked == lanes.size())
    summary.m_side = LaneSummary::Side::All;
  else if (std::all_of(lanes.begin(), lanes.begin() + blocked, isBlocked))
    summary.m_side = LaneSummary::Side::Left;
  else if (std::all_of(lanes.end() - blocked, lanes.end(), isBlocked))
    summary.m_side = LaneSummary::Side::Right;
  return summary;
}

std::string LaneSummaryKey(LaneSummary const & summary)
{
  using Effect = LaneSummary::Effect;
  using Side = LaneSummary::Side;
  switch (summary.m_effect)
  {
  case Effect::None: return {};
  case Effect::Affected:
    return summary.m_side == Side::All ? "traffic_incident_lanes_all_affected" : "traffic_incident_lanes_affected";
  case Effect::Blocked:
    switch (summary.m_side)
    {
    case Side::All: return "traffic_incident_lanes_all_blocked";
    case Side::Left:
      return summary.m_count == 1 ? "traffic_incident_lane_left_blocked" : "traffic_incident_lanes_left_blocked";
    case Side::Right:
      return summary.m_count == 1 ? "traffic_incident_lane_right_blocked" : "traffic_incident_lanes_right_blocked";
    case Side::None: return "traffic_incident_lanes_blocked";
    }
  }
  UNREACHABLE();
}

std::string FormatLaneSummary(LaneSummary const & summary, std::string const & format)
{
  if (summary.m_effect == LaneSummary::Effect::None)
    return {};
  return FormatPlaceholders(format, {std::to_string(summary.m_count), std::to_string(summary.m_total)});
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

std::string FormatPlaceholders(std::string_view format, std::initializer_list<std::string_view> args)
{
  std::string out;
  out.reserve(format.size() + 32);
  for (size_t i = 0; i < format.size(); ++i)
  {
    if (format[i] != '%' || i + 1 == format.size())
    {
      out += format[i];
      continue;
    }

    char const next = format[i + 1];
    if (next == '%')
    {
      out += '%';
      ++i;
      continue;
    }
    if (next < '1' || next > '9')
    {
      out += '%';
      continue;
    }

    size_t const index = static_cast<size_t>(next - '1');
    size_t end = i + 2;
    if (end + 1 < format.size() && format[end] == '$' &&
        (format[end + 1] == 's' || format[end + 1] == '@' || format[end + 1] == 'd'))
    {
      end += 2;
    }

    if (index < args.size())
      out += *(args.begin() + index);
    else
      out.append(format.substr(i, end - i));
    i = end - 1;
  }
  return out;
}

std::string DebugPrint(LaneSummary const & summary)
{
  std::ostringstream out;
  out << "LaneSummary [ effect " << static_cast<int>(summary.m_effect) << ", side " << static_cast<int>(summary.m_side)
      << ", " << static_cast<int>(summary.m_count) << " of " << static_cast<int>(summary.m_total) << " ]";
  return out.str();
}
