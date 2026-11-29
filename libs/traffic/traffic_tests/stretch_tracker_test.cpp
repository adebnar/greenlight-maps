#include "testing/testing.hpp"

#include "traffic/crowd_report.hpp"
#include "traffic/speed_groups.hpp"
#include "traffic/stretch_tracker.hpp"

#include <cmath>
#include <cstdint>
#include <vector>

namespace stretch_tracker_test
{
using namespace traffic;

double constexpr kLimitKmPH = 100.0;
double constexpr kSegmentLengthM = 100.0;
double constexpr kSlowKmPH = 0.2 * kLimitKmPH;

// Drives a tracker along a made-up road, one position per second, and collects the reports.
class Driver
{
public:
  explicit Driver(double startDistM = 2000.0, double totalM = 100000.0)
    : m_distM(startDistM)
    , m_totalM(totalM)
  {
    m_proto.m_region = "US_Test";
    m_proto.m_mapVersion = 261110;
    m_proto.m_featureId = 1;
    m_proto.m_accuracyM = 5.0;
    m_proto.m_limitKmPH = kLimitKmPH;
    m_proto.m_isReportableRoad = true;
  }

  // A new feature starts counting its segments from 0.
  void SetFeature(uint32_t id)
  {
    m_proto.m_featureId = id;
    m_offsetM = 0.0;
  }

  // |copies| > 1 adds extrapolated positions that carry the timestamp of the real one.
  void Drive(double lengthM, double speedKmPH, int copies = 1)
  {
    double const speed = speedKmPH / 3.6;
    int const steps = static_cast<int>(std::lround(lengthM / speed));
    for (int i = 0; i < steps; ++i)
    {
      ++m_time;
      m_distM += speed;
      m_offsetM += speed;
      for (int c = 0; c < copies; ++c)
        AddPosition(0.1 * c);
    }
  }

  // Time passes without positions.
  void Pause(uint64_t seconds) { m_time += seconds; }

  // Time passes without positions while the odometer of the caller goes on.
  void Skip(uint64_t seconds, double odometerM)
  {
    m_time += seconds;
    m_distM += odometerM;
  }

  // The car is at a start-like point (an intermediate point it has just passed): the distance from the start counts
  // from here, the distance from the origin goes on.
  void PassStop() { m_startM = m_distM; }

  std::vector<CrowdReport> m_reports;
  RoutePosition m_proto;
  StretchTracker m_tracker;
  uint64_t m_time = 1795881600 + 17;

private:
  void AddPosition(double extrapolatedM)
  {
    RoutePosition p = m_proto;
    p.m_time = m_time;
    p.m_distFromOriginM = m_distM + extrapolatedM;
    p.m_distFromStartM = m_distM + extrapolatedM - m_startM;
    p.m_distToFinishM = m_totalM - m_distM - extrapolatedM;
    p.m_segment = static_cast<uint16_t>(m_offsetM / kSegmentLengthM);
    if (auto const report = m_tracker.Add(p))
      m_reports.push_back(*report);
  }

  double m_distM;
  double m_startM = 0.0;
  double m_totalM;
  double m_offsetM = 0.0;
};

// Crosses to the next feature, which ends the stretch on the previous one.
void LeaveFeature(Driver & d)
{
  d.SetFeature(d.m_proto.m_featureId + 1);
  d.Drive(100.0, kSlowKmPH);
}

UNIT_TEST(StretchTracker_FreeFlowReportsNothing)
{
  Driver d;
  d.Drive(3000.0, kLimitKmPH);
  LeaveFeature(d);
  TEST(d.m_reports.empty(), ());
}

UNIT_TEST(StretchTracker_SlowStretchIsReported)
{
  Driver d;
  d.m_proto.m_direction = 1;
  d.Drive(795.0, kSlowKmPH);
  uint64_t const lastTime = d.m_time;
  LeaveFeature(d);

  TEST_EQUAL(d.m_reports.size(), 1, ());
  CrowdReport const & r = d.m_reports[0];
  TEST_EQUAL(r.m_region, "US_Test", ());
  TEST_EQUAL(r.m_mapVersion, 261110, ());
  TEST_EQUAL(r.m_featureId, 1, ());
  TEST_EQUAL(r.m_firstSegment, 0, ());
  TEST_EQUAL(r.m_lastSegment, 7, ());
  TEST_EQUAL(r.m_direction, 1, ());
  TEST(r.m_group == SpeedGroup::G2, (r.m_group));
  TEST_EQUAL(r.m_time, RoundReportTime(lastTime), ());
}

UNIT_TEST(StretchTracker_ExtrapolatedCopiesAreIgnored)
{
  Driver plain;
  plain.Drive(795.0, kSlowKmPH);
  LeaveFeature(plain);

  Driver copies;
  copies.Drive(795.0, kSlowKmPH, 5);
  LeaveFeature(copies);

  TEST_EQUAL(plain.m_reports.size(), 1, ());
  TEST(copies.m_reports == plain.m_reports, ());
}

UNIT_TEST(StretchTracker_ShortSlowStretchReportsNothing)
{
  Driver d;
  d.Drive(300.0, kSlowKmPH);
  LeaveFeature(d);
  TEST(d.m_reports.empty(), ());
}

UNIT_TEST(StretchTracker_NearOriginReportsNothing)
{
  Driver d(0.0);
  d.Drive(795.0, kSlowKmPH);
  LeaveFeature(d);
  TEST(d.m_reports.empty(), ());
}

// Within 1000 m after an intermediate point nothing counts, as after the origin; the stretch length is still measured
// from the origin.
UNIT_TEST(StretchTracker_NearStartReportsNothing)
{
  Driver d(5000.0);
  d.PassStop();
  d.Drive(795.0, kSlowKmPH);
  LeaveFeature(d);
  TEST(d.m_reports.empty(), ());

  d.Drive(200.0, kSlowKmPH);
  d.SetFeature(10);
  d.Drive(795.0, kSlowKmPH);
  LeaveFeature(d);
  TEST_EQUAL(d.m_reports.size(), 1, ());
  TEST_EQUAL(d.m_reports[0].m_featureId, 10, ());
}

UNIT_TEST(StretchTracker_NearFinishReportsNothing)
{
  Driver d(2000.0, 3300.0);
  d.Drive(795.0, kSlowKmPH);
  LeaveFeature(d);
  TEST(d.m_reports.empty(), ());
}

UNIT_TEST(StretchTracker_BadAccuracyInTheMiddleReportsNothing)
{
  Driver d;
  d.Drive(600.0, kSlowKmPH);
  d.m_proto.m_accuracyM = 80.0;
  d.Drive(10.0, kSlowKmPH);
  d.m_proto.m_accuracyM = 5.0;
  d.Drive(400.0, kSlowKmPH);
  LeaveFeature(d);
  TEST(d.m_reports.empty(), ());
}

UNIT_TEST(StretchTracker_StretchStartsFreshAfterBadAccuracy)
{
  Driver d;
  d.m_proto.m_accuracyM = 80.0;
  d.Drive(10.0, kSlowKmPH);
  d.m_proto.m_accuracyM = 5.0;
  d.Drive(795.0, kSlowKmPH);
  LeaveFeature(d);
  TEST_EQUAL(d.m_reports.size(), 1, ());
}

UNIT_TEST(StretchTracker_GapInTheMiddleReportsNothing)
{
  Driver d;
  d.Drive(600.0, kSlowKmPH);
  d.Pause(30);
  d.Drive(400.0, kSlowKmPH);
  LeaveFeature(d);
  TEST(d.m_reports.empty(), ());
}

UNIT_TEST(StretchTracker_TimeGoingBackwardsReportsNothing)
{
  Driver d;
  d.Drive(600.0, kSlowKmPH);
  d.m_time -= 300;
  d.Drive(400.0, kSlowKmPH);
  LeaveFeature(d);
  TEST(d.m_reports.empty(), ());
}

UNIT_TEST(StretchTracker_JumpOfThePositionDropsTheStretch)
{
  Driver d;
  d.Drive(600.0, kSlowKmPH);
  d.Skip(0, 3700.0);
  d.Drive(600.0, kSlowKmPH);
  LeaveFeature(d);
  // Only the stretch driven after the jump is reported.
  TEST_EQUAL(d.m_reports.size(), 1, ());
  TEST_GREATER_OR_EQUAL(d.m_reports[0].m_firstSegment, 6, ());
}

UNIT_TEST(StretchTracker_MotorwaySpeedIsNotAJump)
{
  Driver d;
  // 180 km/h is 50 m in 1 s; the limit is raised so that this is a slow stretch.
  d.m_proto.m_limitKmPH = 900.0;
  d.Drive(600.0, 180.0);
  LeaveFeature(d);
  TEST_EQUAL(d.m_reports.size(), 1, ());
}

UNIT_TEST(StretchTracker_NoLimitReportsNothing)
{
  Driver d;
  d.m_proto.m_limitKmPH = 0.0;
  d.Drive(795.0, kSlowKmPH);
  LeaveFeature(d);
  TEST(d.m_reports.empty(), ());
}

UNIT_TEST(StretchTracker_NotReportableRoadReportsNothing)
{
  Driver d;
  d.m_proto.m_isReportableRoad = false;
  d.Drive(795.0, kSlowKmPH);
  LeaveFeature(d);
  TEST(d.m_reports.empty(), ());
}

UNIT_TEST(StretchTracker_ResetDropsStretchInProgress)
{
  Driver d;
  d.Drive(400.0, kSlowKmPH);
  d.m_tracker.Reset();
  d.Drive(400.0, kSlowKmPH);
  LeaveFeature(d);
  TEST(d.m_reports.empty(), ());
}

UNIT_TEST(StretchTracker_FullStretchAfterResetIsReported)
{
  Driver d;
  d.Drive(400.0, kSlowKmPH);
  d.m_tracker.Reset();
  d.SetFeature(5);
  d.Drive(795.0, kSlowKmPH);
  LeaveFeature(d);
  TEST_EQUAL(d.m_reports.size(), 1, ());
  TEST_EQUAL(d.m_reports[0].m_featureId, 5, ());
}

UNIT_TEST(StretchTracker_ShownSlowdownIsClearedAtFreeFlow)
{
  Driver d;
  d.m_proto.m_shown = SpeedGroup::G2;
  d.Drive(795.0, kLimitKmPH);
  LeaveFeature(d);
  TEST_EQUAL(d.m_reports.size(), 1, ());
  TEST(d.m_reports[0].m_group == SpeedGroup::G5, (d.m_reports[0].m_group));
}

UNIT_TEST(StretchTracker_TempBlockShownReportsNothing)
{
  Driver d;
  d.m_proto.m_shown = SpeedGroup::TempBlock;
  d.Drive(795.0, kSlowKmPH);
  LeaveFeature(d);
  TEST(d.m_reports.empty(), ());
}

UNIT_TEST(StretchTracker_LongJamIsReportedInPartsWithoutSharedSegments)
{
  Driver d;
  d.Drive(5000.0, kSlowKmPH);
  LeaveFeature(d);

  TEST_EQUAL(d.m_reports.size(), 3, ());
  for (auto const & r : d.m_reports)
    TEST_EQUAL(r.m_featureId, 1, ());
  for (size_t i = 1; i < d.m_reports.size(); ++i)
    TEST_LESS(d.m_reports[i - 1].m_lastSegment, d.m_reports[i].m_firstSegment, ());
}

UNIT_TEST(StretchTracker_NewMapVersionOnSameFeatureIsNewStretch)
{
  Driver d;
  d.Drive(795.0, kSlowKmPH);
  d.m_proto.m_mapVersion = 261111;
  d.Drive(795.0, kSlowKmPH);
  LeaveFeature(d);

  TEST_EQUAL(d.m_reports.size(), 2, ());
  TEST_EQUAL(d.m_reports[0].m_mapVersion, 261110, ());
  TEST_EQUAL(d.m_reports[1].m_mapVersion, 261111, ());
}

// 17% of the limit is G2; with 9 s more and no more distance it would be G1, with 1000 m more G3.
double constexpr kObservedKmPH = 0.17 * kLimitKmPH;

UNIT_TEST(StretchTracker_PauseIsNotCounted)
{
  Driver d;
  d.Drive(300.0, kObservedKmPH);
  d.m_tracker.Pause();
  d.Pause(9);
  d.Drive(300.0, kObservedKmPH);
  LeaveFeature(d);
  TEST_EQUAL(d.m_reports.size(), 1, ());
  TEST(d.m_reports[0].m_group == SpeedGroup::G2, (d.m_reports[0].m_group));
  TEST_EQUAL(d.m_reports[0].m_firstSegment, 0, ());
  TEST_EQUAL(d.m_reports[0].m_lastSegment, 6, ());
}

UNIT_TEST(StretchTracker_PauseLongerThanGapReportsNothing)
{
  Driver d;
  d.Drive(300.0, kObservedKmPH);
  d.m_tracker.Pause();
  d.Pause(StretchTracker::kMaxGapSec);
  d.Drive(300.0, kObservedKmPH);
  LeaveFeature(d);
  TEST(d.m_reports.empty(), ());
}

// The stretch before the pause is judged on what was observed of it.
UNIT_TEST(StretchTracker_PauseThenOtherFeatureClosesStretch)
{
  Driver d;
  d.Drive(600.0, kObservedKmPH);
  d.m_tracker.Pause();
  d.Pause(5);
  LeaveFeature(d);
  TEST_EQUAL(d.m_reports.size(), 1, ());
  TEST(d.m_reports[0].m_group == SpeedGroup::G2, (d.m_reports[0].m_group));

  Driver shortStretch;
  shortStretch.Drive(400.0, kObservedKmPH);
  shortStretch.m_tracker.Pause();
  shortStretch.Pause(5);
  LeaveFeature(shortStretch);
  TEST(shortStretch.m_reports.empty(), ());
}

// Whether the odometer of the caller counts the distance across the pause or not, the report is the same.
UNIT_TEST(StretchTracker_PauseIgnoresOdometerAcrossIt)
{
  Driver still;
  still.Drive(300.0, kObservedKmPH);
  still.m_tracker.Pause();
  still.Pause(9);
  still.Drive(300.0, kObservedKmPH);
  LeaveFeature(still);

  Driver moving;
  moving.Drive(300.0, kObservedKmPH);
  moving.m_tracker.Pause();
  moving.Skip(9, 1000.0);
  moving.Drive(300.0, kObservedKmPH);
  LeaveFeature(moving);

  TEST_EQUAL(still.m_reports.size(), 1, ());
  TEST(still.m_reports[0].m_group == SpeedGroup::G2, (still.m_reports[0].m_group));
  TEST(moving.m_reports == still.m_reports, ());
}

UNIT_TEST(StretchTracker_PauseWithoutStretchIsHarmless)
{
  Driver plain;
  plain.Drive(795.0, kSlowKmPH);
  LeaveFeature(plain);

  Driver paused;
  paused.m_tracker.Pause();
  paused.Drive(795.0, kSlowKmPH);
  LeaveFeature(paused);

  TEST_EQUAL(plain.m_reports.size(), 1, ());
  TEST(paused.m_reports == plain.m_reports, ());
}

UNIT_TEST(StretchTracker_TwoPausesInOneStretch)
{
  Driver d;
  for (int i = 0; i < 3; ++i)
  {
    if (i > 0)
    {
      d.m_tracker.Pause();
      d.Pause(9);
    }
    d.Drive(200.0, kObservedKmPH);
  }
  LeaveFeature(d);
  TEST_EQUAL(d.m_reports.size(), 1, ());
  TEST(d.m_reports[0].m_group == SpeedGroup::G2, (d.m_reports[0].m_group));
}
}  // namespace stretch_tracker_test
