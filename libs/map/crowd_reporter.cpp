#include "map/crowd_reporter.hpp"

#include "routing/route.hpp"

#include <algorithm>
#include <utility>

double GetCrowdSegmentLimitKmPH(std::vector<routing::RouteSegment> const & segments, size_t idx, time_t time)
{
  if (idx >= segments.size())
    return 0.0;

  auto const & road = segments[idx].GetSegment();
  for (size_t i = idx; i < segments.size(); ++i)
  {
    auto const & segment = segments[i].GetSegment();
    if (segment.GetMwmId() != road.GetMwmId() || segment.GetFeatureId() != road.GetFeatureId() ||
        segment.IsForward() != road.IsForward())
    {
      break;
    }
    if (auto const limit = segments[i].GetSpeedLimit(time); limit.IsValid() && limit.IsNumeric())
      return limit.GetSpeedKmPH();
  }
  return 0.0;
}

double GetCrowdDistToLegEndM(std::vector<routing::RouteSegment> const & segments, size_t endSegmentIdx,
                             double distFromBeginM)
{
  if (endSegmentIdx == 0 || endSegmentIdx > segments.size())
    return 0.0;
  return std::max(segments[endSegmentIdx - 1].GetDistFromBeginningMeters() - distFromBeginM, 0.0);
}

CrowdReporter::CrowdReporter(traffic::CrowdReportSender sender, GetBaseUrlFn getBaseUrl)
  : m_sender(std::move(sender))
  , m_getBaseUrl(std::move(getBaseUrl))
{}

bool CrowdReporter::IsObserving(Context const & context) const
{
  return m_enabled && context.m_isVehicle && context.m_isOnRouteAndFollowing && !context.m_isTrack &&
         !m_getBaseUrl().empty();
}

bool CrowdReporter::IsPausing(Context const & context) const
{
  return m_enabled && context.m_isVehicle && context.m_isRebuilding && !context.m_isTrack && !m_getBaseUrl().empty();
}

double CrowdReporter::GetDistFromOrigin(double distOnRouteM)
{
  if (!m_routeStartM)
    m_routeStartM = distOnRouteM;
  m_routeLastM = std::max(distOnRouteM, *m_routeStartM);
  double const distFromOriginM = m_previousRoutesM + (m_routeLastM - *m_routeStartM);
  if (std::exchange(m_isCheckpointPassed, false))
    m_lastCheckpointM = distFromOriginM;
  return distFromOriginM;
}

void CrowdReporter::OnLocation(Context const & context, traffic::RoutePosition const & position)
{
  // A stretch never spans a gap in the gating; a rebuilt route is only a moment without positions.
  if (!IsObserving(context))
  {
    if (IsPausing(context))
      m_tracker.Pause();
    else
      m_tracker.Reset();
    return;
  }

  if (auto const report = m_tracker.Add(position))
    m_sender.Send(m_getBaseUrl(), *report);
}

void CrowdReporter::OnRouteChanged()
{
  // The old route stays in use until the new one is installed: the distances are still measured on it.
  m_tracker.Pause();
}

void CrowdReporter::OnNewRoute()
{
  m_tracker.Pause();
  // A rebuilt route begins where the car is: what was driven so far keeps counting from the same origin.
  if (m_routeStartM)
    m_previousRoutesM += m_routeLastM - *m_routeStartM;
  m_routeStartM.reset();
}

double CrowdReporter::GetDistFromStart(double distFromOriginM) const
{
  return distFromOriginM - m_lastCheckpointM;
}

void CrowdReporter::OnCheckpointPassed()
{
  // The session tells it before the position that passed it is observed; that position is where the car stopped.
  m_isCheckpointPassed = true;
}

void CrowdReporter::OnLeftRoute()
{
  m_tracker.Reset();
}

void CrowdReporter::OnNavigationEnded()
{
  m_tracker.Reset();
  m_sender.DropPending();
  m_previousRoutesM = 0.0;
  m_routeStartM.reset();
  m_lastCheckpointM = 0.0;
  m_isCheckpointPassed = false;
}

void CrowdReporter::SetEnabled(bool enabled)
{
  m_enabled = enabled;
  if (!enabled)
  {
    m_tracker.Reset();
    m_sender.DropPending();
  }
}
