#include "routing/incidents_on_route.hpp"

#include "geometry/mercator.hpp"

#include <algorithm>
#include <sstream>

namespace routing
{
void SetIncidentsOfMwm(NumMwmId mwmId, std::vector<traffic::Incident> const & incidents, IncidentsBySegment & table)
{
  std::erase_if(table, [mwmId](auto const & entry) { return entry.first.GetMwmId() == mwmId; });
  for (auto const & incident : incidents)
  {
    if (!incident.m_segment)
      continue;
    auto const & id = *incident.m_segment;
    Segment const segment(mwmId, id.GetFid(), id.GetIdx(),
                          id.GetDir() == traffic::TrafficInfo::RoadSegmentId::kForwardDirection);
    table.emplace(segment, IncidentOnSegment{incident.m_kind, mercator::FromLatLon(incident.m_position),
                                             incident.m_lanes, incident.m_closesRoad});
  }
}

std::optional<IncidentAhead> FindIncidentAhead(std::vector<RouteSegment> const & segments, double passedM,
                                               IncidentsBySegment const & incidents, double lookAheadM)
{
  if (incidents.empty())
    return {};

  // The first segment that ends after the margin behind the position.
  auto const first = std::partition_point(segments.cbegin(), segments.cend(), [passedM](RouteSegment const & s)
  { return s.GetDistFromBeginningMeters() < passedM - kIncidentPassedMarginM; });

  IncidentOnSegment const * nearest = nullptr;
  double nearestM = 0.0;
  for (auto it = first; it != segments.cend(); ++it)
  {
    bool const isFirst = it == segments.cbegin();
    double const endM = it->GetDistFromBeginningMeters();
    // The first segment of a route has no junction before it; its incidents are put at its end.
    double const startM = isFirst ? endM : std::prev(it)->GetDistFromBeginningMeters();
    if (startM - passedM > lookAheadM || (nearest && startM > nearestM))
      break;

    auto const [begin, end] = incidents.equal_range(it->GetSegment());
    for (auto entry = begin; entry != end; ++entry)
    {
      double coef = 1.0;
      if (!isFirst)
      {
        m2::PointD const & a = std::prev(it)->GetJunction().GetPoint();
        m2::PointD const ab = it->GetJunction().GetPoint() - a;
        double const squaredLength = ab.SquaredLength();
        if (squaredLength > 0.0)
          coef = std::clamp(m2::DotProduct(entry->second.m_point - a, ab) / squaredLength, 0.0, 1.0);
      }
      double const atM = startM + coef * (endM - startM);
      if (atM < passedM - kIncidentPassedMarginM || atM - passedM > lookAheadM)
        continue;
      if (!nearest || atM < nearestM)
      {
        nearest = &entry->second;
        nearestM = atM;
      }
    }
  }

  if (!nearest)
    return {};
  return IncidentAhead{nearest->m_kind, std::max(0.0, nearestM - passedM), nearest->m_lanes, nearest->m_closesRoad};
}

std::string DebugPrint(IncidentAhead const & incident)
{
  std::ostringstream out;
  out << "IncidentAhead [ " << DebugPrint(incident.m_kind) << ", " << incident.m_distanceM << " m, lanes:";
  for (auto const lane : incident.m_lanes)
    out << " " << static_cast<int>(lane);
  out << (incident.m_closesRoad ? ", closes the road" : "") << " ]";
  return out.str();
}
}  // namespace routing
