#pragma once

#include "traffic/crowd_report.hpp"
#include "traffic/speed_groups.hpp"

#include <cstdint>
#include <optional>
#include <string>

namespace traffic
{
// One position of the car on its route, as navigation knows it.
struct RoutePosition
{
  uint64_t m_time = 0;             // Seconds since the epoch, of the GPS fix.
  double m_distFromOriginM = 0.0;  // Along the roads driven since following started.
  double m_distToFinishM = 0.0;
  double m_accuracyM = 0.0;
  // The road segment the position is on.
  std::string m_region;
  int64_t m_mapVersion = 0;
  uint32_t m_featureId = 0;
  uint16_t m_segment = 0;
  uint8_t m_direction = 0;
  double m_limitKmPH = 0.0;  // 0: no limit known.
  SpeedGroup m_shown = SpeedGroup::Unknown;
  bool m_isReportableRoad = false;
};

// Turns the positions of a drive into reports. When in doubt it reports nothing.
class StretchTracker
{
public:
  static double constexpr kMinStretchM = 500.0;
  static double constexpr kMaxStretchM = 2000.0;
  static double constexpr kTripEndsM = 1000.0;
  static double constexpr kMaxAccuracyM = 50.0;
  static uint64_t constexpr kMaxGapSec = 10;

  // Returns a report if this position completes a stretch for which one is due.
  std::optional<CrowdReport> Add(RoutePosition const & position);
  // The car left the route, the route changed or navigation paused: the stretch in progress is dropped.
  void Reset();

private:
  // Consecutive positions on one feature, in one direction, in one map.
  struct Stretch
  {
    explicit Stretch(RoutePosition const & first);
    void Extend(RoutePosition const & p);
    double LengthM() const { return m_last.m_distFromOriginM - m_first.m_distFromOriginM; }
    std::optional<CrowdReport> MakeReport() const;

    RoutePosition m_first;
    RoutePosition m_last;
    double m_limitKmPH;
    uint16_t m_minSegment;
    uint16_t m_maxSegment;
    SpeedGroup m_shown;
  };

  static bool IsUsable(RoutePosition const & p);

  std::optional<Stretch> m_stretch;
  std::optional<uint64_t> m_lastTime;
  // After a stretch is cut at kMaxStretchM, the position it ended on is not part of the next one.
  std::optional<RoutePosition> m_cutAt;
};
}  // namespace traffic
