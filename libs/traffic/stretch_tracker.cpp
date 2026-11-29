#include "traffic/stretch_tracker.hpp"

#include <algorithm>
#include <utility>

namespace traffic
{
namespace
{
// A TempBlock on the stretch counts as the slowest thing shown; Unknown is shown only if nothing else is.
SpeedGroup Slowest(SpeedGroup a, SpeedGroup b)
{
  if (a == SpeedGroup::TempBlock || b == SpeedGroup::TempBlock)
    return SpeedGroup::TempBlock;
  return std::min(a, b);
}

bool IsSameRoad(RoutePosition const & a, RoutePosition const & b)
{
  return a.m_featureId == b.m_featureId && a.m_direction == b.m_direction && a.m_mapVersion == b.m_mapVersion &&
         a.m_region == b.m_region;
}
}  // namespace

StretchTracker::Stretch::Stretch(RoutePosition const & first)
  : m_first(first)
  , m_last(first)
  , m_limitKmPH(first.m_limitKmPH)
  , m_minSegment(first.m_segment)
  , m_maxSegment(first.m_segment)
  , m_shown(first.m_shown)
{}

void StretchTracker::Stretch::Extend(RoutePosition const & p)
{
  m_last = p;
  m_limitKmPH = std::min(m_limitKmPH, p.m_limitKmPH);
  m_minSegment = std::min(m_minSegment, p.m_segment);
  m_maxSegment = std::max(m_maxSegment, p.m_segment);
  m_shown = Slowest(m_shown, p.m_shown);
}

void StretchTracker::Stretch::ExtendAfterPause(RoutePosition const & p)
{
  m_pausedM += p.m_distFromOriginM - m_last.m_distFromOriginM;
  m_pausedSec += p.m_time - m_last.m_time;
  Extend(p);
}

std::optional<CrowdReport> StretchTracker::Stretch::MakeReport() const
{
  if (LengthM() < kMinStretchM || DurationSec() == 0)
    return std::nullopt;

  double const speedKmPH = LengthM() / static_cast<double>(DurationSec()) * 3.6;
  auto const observed = GetSpeedGroupByPercentage(100.0 * speedKmPH / m_limitKmPH);
  if (!IsReportDue(observed, m_shown))
    return std::nullopt;

  CrowdReport report;
  report.m_region = m_first.m_region;
  report.m_mapVersion = m_first.m_mapVersion;
  report.m_featureId = m_first.m_featureId;
  report.m_firstSegment = m_minSegment;
  report.m_lastSegment = m_maxSegment;
  report.m_direction = m_first.m_direction;
  report.m_group = observed;
  report.m_time = RoundReportTime(m_last.m_time);
  return report;
}

// static
bool StretchTracker::IsUsable(RoutePosition const & p)
{
  return p.m_isReportableRoad && p.m_limitKmPH > 0.0 && p.m_accuracyM <= kMaxAccuracyM &&
         p.m_distFromStartM >= kTripEndsM && p.m_distToFinishM >= kTripEndsM;
}

std::optional<CrowdReport> StretchTracker::Add(RoutePosition const & p)
{
  // Extrapolated copies of the previous fix.
  if (m_lastTime && *m_lastTime == p.m_time)
    return std::nullopt;

  bool const isGap = m_lastTime && (p.m_time < *m_lastTime || p.m_time - *m_lastTime > kMaxGapSec);
  m_lastTime = p.m_time;
  bool const afterPause = std::exchange(m_isPaused, false);
  // A step that is faster than a car can drive (e.g. the route position jumped after a rebuild) is handled like a gap.
  // The interval across a pause is not counted, so it is not checked.
  bool const isJump = m_stretch && !afterPause && p.m_time > m_stretch->m_last.m_time &&
                      p.m_distFromOriginM - m_stretch->m_last.m_distFromOriginM >
                          kMaxSpeedMps * static_cast<double>(p.m_time - m_stretch->m_last.m_time);
  if (isGap || isJump)
  {
    m_stretch.reset();
    m_cutAt.reset();
  }

  std::optional<CrowdReport> result;
  if (m_stretch && !IsSameRoad(m_stretch->m_first, p))
  {
    result = m_stretch->MakeReport();
    m_stretch.reset();
  }

  if (m_cutAt && (!IsSameRoad(*m_cutAt, p) || p.m_segment != m_cutAt->m_segment))
    m_cutAt.reset();

  if (!IsUsable(p))
  {
    m_stretch.reset();
    m_cutAt.reset();
    return result;
  }

  if (m_cutAt)
    return result;

  if (m_stretch && afterPause)
    m_stretch->ExtendAfterPause(p);
  else if (m_stretch)
    m_stretch->Extend(p);
  else
    m_stretch.emplace(p);

  if (m_stretch->LengthM() >= kMaxStretchM)
  {
    result = m_stretch->MakeReport();
    m_cutAt = p;
    m_stretch.reset();
  }
  return result;
}

void StretchTracker::Reset()
{
  m_stretch.reset();
  m_cutAt.reset();
  m_lastTime.reset();
  m_isPaused = false;
}

void StretchTracker::Pause()
{
  m_isPaused = true;
}
}  // namespace traffic
