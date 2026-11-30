#include "testing/testing.hpp"

#include "map/crowd_reporter.hpp"
#include "map/framework.hpp"

#include "traffic/crowd_report.hpp"
#include "traffic/crowd_report_sender.hpp"
#include "traffic/stretch_tracker.hpp"
#include "traffic/traffic_server_url.hpp"

#include "routing/route.hpp"
#include "routing/segment.hpp"

#include "routing_common/maxspeed_conversion.hpp"

#include "platform/measurement_utils.hpp"
#include "platform/settings.hpp"

#include "private.h"

#include <algorithm>
#include <chrono>
#include <cstdint>
#include <functional>
#include <optional>
#include <string>
#include <utility>
#include <vector>

namespace crowd_reporter_tests
{
using traffic::RoutePosition;

std::string const kUrl = "https://reports.example.org/";
double constexpr kLimitKmPH = 100.0;
double constexpr kSlowMPS = 5.0;  // 18 km/h where 100 km/h is the limit

CrowdReporter::Context constexpr kNavigating{.m_isVehicle = true, .m_isOnRouteAndFollowing = true, .m_isTrack = false};

// A reporter with a sender that keeps its delayed tasks until RunPending(), and a made-up drive on a motorway.
class Fixture
{
public:
  Fixture()
    : m_reporter(traffic::CrowdReportSender([this](std::string const & url, std::string const & body)
  { m_posted.emplace_back(url, body); }, [this](std::chrono::seconds, std::function<void()> && task)
  { m_tasks.push_back(std::move(task)); }, [] { return uint32_t{0}; }),
                 [this] { return m_url; })
  {}

  // Positions one second apart on feature |featureId|; the distances are those of the current route.
  void Drive(uint32_t featureId, double lengthM, CrowdReporter::Context const & context = kNavigating)
  {
    for (double drivenM = 0.0; drivenM < lengthM; drivenM += kSlowMPS)
    {
      ++m_time;
      m_onRouteM += kSlowMPS;
      RoutePosition p;
      p.m_time = m_time;
      p.m_accuracyM = 5.0;
      p.m_region = "US_Test";
      p.m_mapVersion = 261110;
      p.m_featureId = featureId;
      p.m_segment = static_cast<uint16_t>(drivenM / 100.0);
      p.m_limitKmPH = kLimitKmPH;
      p.m_isReportableRoad = true;
      p.m_distToFinishM = 100000.0;
      if (m_nextStopSegments)
        p.m_distToFinishM = std::min(p.m_distToFinishM, GetCrowdDistToLegEndM(*m_nextStopSegments, 1, m_onRouteM));
      if (m_reporter.IsObserving(context))
      {
        p.m_distFromOriginM = m_reporter.GetDistFromOrigin(m_onRouteM);
        p.m_distFromStartM = m_reporter.GetDistFromStart(p.m_distFromOriginM);
      }
      m_reporter.OnLocation(context, p);
    }
  }

  // Past the 1000 m of the trip's start, where nothing is reported.
  void LeaveOrigin(CrowdReporter::Context const & context = kNavigating) { Drive(3, 1100.0, context); }

  // A slow stretch of 600 m on feature 1 away from the origin, closed by the next feature.
  void DriveSlowStretch(CrowdReporter::Context const & context = kNavigating)
  {
    LeaveOrigin(context);
    Drive(1, 600.0, context);
    Drive(2, kSlowMPS, context);
  }

  // A route rebuilt from where the car is, as the session does it: the rebuild starts, the car keeps driving on the
  // old route for |oldRouteM| (on feature |featureId|) until the new one is installed, whose distances start again
  // from 0.
  void Reroute(uint32_t featureId = 1, double oldRouteM = kSlowMPS)
  {
    m_reporter.OnRouteChanged();
    Drive(featureId, oldRouteM);
    m_reporter.OnNewRoute();
    m_onRouteM = 0.0;
  }

  // The current leg of the route ends at an intermediate point |aheadM| from here.
  void SetNextStop(double aheadM)
  {
    routing::RouteSegment segment(routing::Segment(1, 0, 0, true), {}, {}, {});
    segment.SetDistancesAndTime(m_onRouteM + aheadM, 0.0, 0.0);
    m_nextStopSegments = {std::move(segment)};
  }

  // The car passes the intermediate point, as the session tells it, and the route goes on to the finish.
  void PassStop()
  {
    m_reporter.OnCheckpointPassed();
    m_nextStopSegments.reset();
  }

  void RunPending()
  {
    auto tasks = std::move(m_tasks);
    m_tasks.clear();
    for (auto & task : tasks)
      task();
  }

  std::vector<std::pair<std::string, std::string>> m_posted;
  std::vector<std::function<void()>> m_tasks;
  std::string m_url = kUrl;
  uint64_t m_time = 1795881600;
  double m_onRouteM = 0.0;
  std::optional<std::vector<routing::RouteSegment>> m_nextStopSegments;
  CrowdReporter m_reporter;
};

UNIT_TEST(CrowdReporter_DisabledByDefault)
{
  CrowdReporter const reporter;
  TEST(!reporter.IsEnabled(), ());
}

UNIT_TEST(CrowdReporter_SlowStretchIsReported)
{
  Fixture f;
  f.m_reporter.SetEnabled(true);
  TEST(f.m_reporter.IsEnabled(), ());
  f.DriveSlowStretch();
  f.RunPending();
  TEST_EQUAL(f.m_posted.size(), 1, ());
  TEST_EQUAL(f.m_posted[0].first, kUrl + "report", ());
  TEST(f.m_posted[0].second.find("\"f\":1,") != std::string::npos, (f.m_posted[0].second));
}

UNIT_TEST(CrowdReporter_NothingWhenSharingIsOff)
{
  Fixture f;
  TEST(!f.m_reporter.IsObserving(kNavigating), ());
  f.DriveSlowStretch();
  f.RunPending();
  TEST(f.m_tasks.empty() && f.m_posted.empty(), ());
}

UNIT_TEST(CrowdReporter_NothingOutsideCarNavigation)
{
  auto constexpr kNotVehicle = CrowdReporter::Context{false, true, false};
  auto constexpr kNotFollowing = CrowdReporter::Context{true, false, false};
  auto constexpr kTrack = CrowdReporter::Context{true, true, true};
  for (auto const & context : {kNotVehicle, kNotFollowing, kTrack})
  {
    Fixture f;
    f.m_reporter.SetEnabled(true);
    TEST(!f.m_reporter.IsObserving(context), ());
    f.DriveSlowStretch(context);
    f.RunPending();
    TEST(f.m_posted.empty(), ());
  }
}

UNIT_TEST(CrowdReporter_NothingWithoutReportUrl)
{
  Fixture f;
  f.m_url.clear();
  f.m_reporter.SetEnabled(true);
  TEST(!f.m_reporter.IsObserving(kNavigating), ());
  f.DriveSlowStretch();
  f.RunPending();
  TEST(f.m_tasks.empty() && f.m_posted.empty(), ());
}

// A gap in the gating ends the stretch: its two halves are too short to be reported.
UNIT_TEST(CrowdReporter_GateGapDropsStretch)
{
  Fixture f;
  f.m_reporter.SetEnabled(true);
  f.LeaveOrigin();
  f.Drive(1, 300.0);
  f.Drive(1, 2 * kSlowMPS, CrowdReporter::Context{true, false, false});
  f.Drive(1, 300.0);
  f.Drive(2, kSlowMPS);
  f.RunPending();
  TEST(f.m_posted.empty(), ());
}

// Traffic changes rebuild the route every minute or so: a slow stretch must survive it.
UNIT_TEST(CrowdReporter_RouteChangeKeepsStretch)
{
  Fixture f;
  f.m_reporter.SetEnabled(true);
  f.LeaveOrigin();
  f.Drive(1, 300.0);
  f.Reroute();
  f.Drive(1, 300.0);
  f.Drive(2, kSlowMPS);
  f.RunPending();
  TEST_EQUAL(f.m_posted.size(), 1, ());
  TEST(f.m_posted[0].second.find("\"f\":1,") != std::string::npos, (f.m_posted[0].second));
}

// Leaving the route drops the stretch, even when the route is rebuilt before the next position.
UNIT_TEST(CrowdReporter_LeavingRouteDropsStretch)
{
  auto constexpr kLeft = CrowdReporter::Context{true, false, false, false};
  auto constexpr kRebuilding = CrowdReporter::Context{true, false, false, true};
  for (bool const withPositions : {true, false})
  {
    Fixture f;
    f.m_reporter.SetEnabled(true);
    f.LeaveOrigin();
    f.Drive(1, 300.0);
    f.m_reporter.OnLeftRoute();
    if (withPositions)
    {
      f.Drive(1, kSlowMPS, kLeft);
      f.Drive(1, kSlowMPS, kRebuilding);
    }
    f.Reroute(1, 0.0 /* oldRouteM */);
    f.Drive(1, 300.0);
    f.Drive(2, kSlowMPS);
    f.RunPending();
    TEST(f.m_posted.empty(), (withPositions));

    // A full stretch after it is reported.
    f.Drive(2, 600.0);
    f.Drive(4, kSlowMPS);
    f.RunPending();
    TEST_EQUAL(f.m_posted.size(), 1, (withPositions));
    TEST(f.m_posted[0].second.find("\"f\":2,") != std::string::npos, (f.m_posted[0].second));
  }
}

UNIT_TEST(CrowdReporter_RebuildingPausesOtherGatesReset)
{
  auto constexpr kRebuilding = CrowdReporter::Context{true, false, false, true};
  auto constexpr kRebuildingTrack = CrowdReporter::Context{true, false, true, true};
  auto constexpr kRebuildingNotVehicle = CrowdReporter::Context{false, false, false, true};
  auto constexpr kNotFollowing = CrowdReporter::Context{true, false, false, false};
  for (auto const & context : {kRebuilding, kRebuildingTrack, kRebuildingNotVehicle, kNotFollowing})
  {
    Fixture f;
    f.m_reporter.SetEnabled(true);
    f.LeaveOrigin();
    f.Drive(1, 300.0);
    f.Drive(1, 3 * kSlowMPS, context);
    f.Drive(1, 300.0);
    f.Drive(2, kSlowMPS);
    f.RunPending();
    TEST_EQUAL(f.m_posted.size(), context.m_isRebuilding && context.m_isVehicle && !context.m_isTrack ? 1 : 0, ());
  }
}

UNIT_TEST(CrowdReporter_NavigationEndDropsPending)
{
  Fixture f;
  f.m_reporter.SetEnabled(true);
  f.DriveSlowStretch();
  TEST_EQUAL(f.m_tasks.size(), 1, ());
  f.m_reporter.OnNavigationEnded();
  f.RunPending();
  TEST(f.m_posted.empty(), ());
}

UNIT_TEST(CrowdReporter_SharingOffDropsPending)
{
  Fixture f;
  f.m_reporter.SetEnabled(true);
  f.DriveSlowStretch();
  TEST_EQUAL(f.m_tasks.size(), 1, ());
  f.m_reporter.SetEnabled(false);
  TEST(!f.m_reporter.IsEnabled(), ());
  f.RunPending();
  TEST(f.m_posted.empty(), ());
}

// The origin is where the first observed position was; distances of later routes add up.
UNIT_TEST(CrowdReporter_DistFromOriginAcrossReroutes)
{
  CrowdReporter reporter;
  TEST_ALMOST_EQUAL_ABS(reporter.GetDistFromOrigin(300.0), 0.0, 1e-9, ());
  TEST_ALMOST_EQUAL_ABS(reporter.GetDistFromOrigin(700.0), 400.0, 1e-9, ());
  reporter.OnRouteChanged();
  reporter.OnNewRoute();
  TEST_ALMOST_EQUAL_ABS(reporter.GetDistFromOrigin(10.0), 400.0, 1e-9, ());
  TEST_ALMOST_EQUAL_ABS(reporter.GetDistFromOrigin(260.0), 650.0, 1e-9, ());
  // Never less than what was driven before.
  TEST_ALMOST_EQUAL_ABS(reporter.GetDistFromOrigin(0.0), 400.0, 1e-9, ());
  reporter.OnNavigationEnded();
  TEST_ALMOST_EQUAL_ABS(reporter.GetDistFromOrigin(5000.0), 0.0, 1e-9, ());
}

// The session keeps the old route until the rebuilt one is installed: the distance follows the route in use.
UNIT_TEST(CrowdReporter_DistFromOriginFollowsRouteInUse)
{
  CrowdReporter reporter;
  TEST_ALMOST_EQUAL_ABS(reporter.GetDistFromOrigin(300.0), 0.0, 1e-9, ());
  TEST_ALMOST_EQUAL_ABS(reporter.GetDistFromOrigin(5000.0), 4700.0, 1e-9, ());
  reporter.OnRouteChanged();
  // Still the old route.
  TEST_ALMOST_EQUAL_ABS(reporter.GetDistFromOrigin(5020.0), 4720.0, 1e-9, ());
  TEST_ALMOST_EQUAL_ABS(reporter.GetDistFromOrigin(5040.0), 4740.0, 1e-9, ());
  // The new route begins where the car is; its first reading is its start.
  reporter.OnNewRoute();
  TEST_ALMOST_EQUAL_ABS(reporter.GetDistFromOrigin(10.0), 4740.0, 1e-9, ());
  TEST_ALMOST_EQUAL_ABS(reporter.GetDistFromOrigin(30.0), 4760.0, 1e-9, ());
  TEST_ALMOST_EQUAL_ABS(reporter.GetDistFromOrigin(50.0), 4780.0, 1e-9, ());
  // And again.
  reporter.OnRouteChanged();
  TEST_ALMOST_EQUAL_ABS(reporter.GetDistFromOrigin(70.0), 4800.0, 1e-9, ());
  reporter.OnNewRoute();
  TEST_ALMOST_EQUAL_ABS(reporter.GetDistFromOrigin(5.0), 4800.0, 1e-9, ());
  TEST_ALMOST_EQUAL_ABS(reporter.GetDistFromOrigin(25.0), 4820.0, 1e-9, ());
}

// A rebuild that brings no new route: the session goes on with the old one, and so does the distance.
UNIT_TEST(CrowdReporter_DistFromOriginWhenRebuildFails)
{
  CrowdReporter reporter;
  TEST_ALMOST_EQUAL_ABS(reporter.GetDistFromOrigin(300.0), 0.0, 1e-9, ());
  TEST_ALMOST_EQUAL_ABS(reporter.GetDistFromOrigin(5000.0), 4700.0, 1e-9, ());
  reporter.OnRouteChanged();
  TEST_ALMOST_EQUAL_ABS(reporter.GetDistFromOrigin(5020.0), 4720.0, 1e-9, ());
  TEST_ALMOST_EQUAL_ABS(reporter.GetDistFromOrigin(5040.0), 4740.0, 1e-9, ());
  TEST_ALMOST_EQUAL_ABS(reporter.GetDistFromOrigin(5600.0), 5300.0, 1e-9, ());
}

// A reroute does not move the origin, and what was driven before it counts.
UNIT_TEST(CrowdReporter_RerouteKeepsOrigin)
{
  // Rerouted at 900 m: the slow stretch from 1200 m to 1800 m of the trip is reported. Were the origin moved to the
  // reroute, the stretch would be within 1000 m of it.
  Fixture f;
  f.m_reporter.SetEnabled(true);
  f.Drive(3, 900.0);
  f.Reroute(3);
  f.Drive(3, 300.0);
  f.Drive(1, 600.0);
  f.Drive(2, kSlowMPS);
  f.RunPending();
  TEST_EQUAL(f.m_posted.size(), 1, ());
}

// With live traffic the route is rebuilt about once a minute: a 3 km slow motorway stretch is still reported, cut at
// kMaxStretchM and closed by the next feature.
UNIT_TEST(CrowdReporter_ReportedWithRebuildEveryMinute)
{
  Fixture f;
  f.m_reporter.SetEnabled(true);
  f.LeaveOrigin();
  for (int i = 0; i < 10; ++i)
  {
    f.Drive(1, 60 * kSlowMPS - kSlowMPS);
    f.Reroute(1);
  }
  f.Drive(2, kSlowMPS);
  f.RunPending();
  TEST_EQUAL(f.m_posted.size(), 2, ());
  for (auto const & [url, body] : f.m_posted)
    TEST(body.find("\"f\":1,") != std::string::npos, (body));
}

// An intermediate point of the route is a trip end, as the finish is: nothing within 1000 m before it.
UNIT_TEST(CrowdReporter_NothingBeforeStop)
{
  Fixture f;
  f.m_reporter.SetEnabled(true);
  f.LeaveOrigin();
  f.SetNextStop(900.0);
  f.Drive(1, 600.0);
  f.Drive(2, kSlowMPS);
  f.RunPending();
  TEST(f.m_posted.empty(), ());
}

// And as the origin: nothing within 1000 m after it, even when the route is rebuilt after it.
UNIT_TEST(CrowdReporter_NothingAfterStop)
{
  for (bool const withReroute : {false, true})
  {
    Fixture f;
    f.m_reporter.SetEnabled(true);
    f.LeaveOrigin();
    f.SetNextStop(10.0);
    f.Drive(3, 10.0);
    f.PassStop();
    if (withReroute)
      f.Reroute(3);
    f.Drive(1, 600.0);
    f.Drive(2, kSlowMPS);
    f.RunPending();
    TEST(f.m_posted.empty(), (withReroute));

    // Past the 1000 m after the stop a slow stretch is reported.
    f.Drive(2, 400.0);
    f.Drive(4, 600.0);
    f.Drive(5, kSlowMPS);
    f.RunPending();
    TEST_EQUAL(f.m_posted.size(), 1, (withReroute));
    TEST(f.m_posted[0].second.find("\"f\":4,") != std::string::npos, (f.m_posted[0].second));
  }
}

// In the middle of a leg a stop changes nothing.
UNIT_TEST(CrowdReporter_ReportedBetweenStops)
{
  Fixture f;
  f.m_reporter.SetEnabled(true);
  f.SetNextStop(5000.0);
  f.DriveSlowStretch();
  f.RunPending();
  TEST_EQUAL(f.m_posted.size(), 1, ());
}

UNIT_TEST(CrowdReporter_DistFromStart)
{
  CrowdReporter reporter;
  TEST_ALMOST_EQUAL_ABS(reporter.GetDistFromStart(reporter.GetDistFromOrigin(300.0)), 0.0, 1e-9, ());
  TEST_ALMOST_EQUAL_ABS(reporter.GetDistFromStart(reporter.GetDistFromOrigin(1500.0)), 1200.0, 1e-9, ());
  // The stop is where the next position is.
  reporter.OnCheckpointPassed();
  TEST_ALMOST_EQUAL_ABS(reporter.GetDistFromStart(reporter.GetDistFromOrigin(1600.0)), 0.0, 1e-9, ());
  TEST_ALMOST_EQUAL_ABS(reporter.GetDistFromStart(reporter.GetDistFromOrigin(2100.0)), 500.0, 1e-9, ());
  reporter.OnRouteChanged();
  reporter.OnNewRoute();
  TEST_ALMOST_EQUAL_ABS(reporter.GetDistFromStart(reporter.GetDistFromOrigin(0.0)), 500.0, 1e-9, ());
  TEST_ALMOST_EQUAL_ABS(reporter.GetDistFromStart(reporter.GetDistFromOrigin(700.0)), 1200.0, 1e-9, ());
  // A new trip starts from its origin.
  reporter.OnCheckpointPassed();
  reporter.OnNavigationEnded();
  TEST_ALMOST_EQUAL_ABS(reporter.GetDistFromStart(reporter.GetDistFromOrigin(100.0)), 0.0, 1e-9, ());
  TEST_ALMOST_EQUAL_ABS(reporter.GetDistFromStart(reporter.GetDistFromOrigin(1300.0)), 1200.0, 1e-9, ());
}

// The settings and the traffic layer, through Framework.
class ScopedSettings
{
public:
  ScopedSettings()
  {
    for (auto const & key : kKeys)
    {
      std::string value;
      m_saved.emplace_back(key, settings::Get(key, value) ? std::optional(value) : std::nullopt);
      settings::Delete(key);
    }
  }

  ~ScopedSettings()
  {
    for (auto const & [key, value] : m_saved)
      if (value)
        settings::Set(key, *value);
      else
        settings::Delete(key);
  }

private:
  static inline std::vector<std::string> const kKeys = {"TrafficEnabled", "TrafficShareSpeeds", "TrafficReportBaseUrl"};
  std::vector<std::pair<std::string, std::optional<std::string>>> m_saved;
};

bool IsReporting(Framework & framework)
{
  return framework.GetRoutingManager().IsCrowdReportsEnabled();
}

void SetTraffic(Framework & framework, bool enabled)
{
  // As the platforms do it.
  framework.GetTrafficManager().SetEnabled(enabled);
  Framework::SaveTrafficEnabled(enabled);
}

UNIT_TEST(CrowdReporter_SharingIsOffByDefault)
{
  ScopedSettings const guard;
  TEST(!Framework::LoadTrafficSharingEnabled(), ());
  Framework framework({}, false /* loadMaps */);
  SetTraffic(framework, true);
  TEST(!framework.IsTrafficSharingEnabled(), ());
}

UNIT_TEST(CrowdReporter_SharingNeedsTraffic)
{
  ScopedSettings const guard;
  Framework framework({}, false /* loadMaps */);
  SetTraffic(framework, false);
  framework.SetTrafficSharingEnabled(true);
  TEST(!framework.IsTrafficSharingEnabled(), ());
  TEST(!Framework::LoadTrafficSharingEnabled(), ());

  SetTraffic(framework, true);
  TEST(!framework.IsTrafficSharingEnabled(), ());
  framework.SetTrafficSharingEnabled(true);
  TEST(framework.IsTrafficSharingEnabled(), ());
  TEST(Framework::LoadTrafficSharingEnabled(), ());
  TEST(IsReporting(framework), ());
}

UNIT_TEST(CrowdReporter_TrafficOffTurnsSharingOff)
{
  ScopedSettings const guard;
  Framework framework({}, false /* loadMaps */);
  SetTraffic(framework, true);
  framework.SetTrafficSharingEnabled(true);
  TEST(framework.IsTrafficSharingEnabled(), ());

  SetTraffic(framework, false);
  TEST(!framework.IsTrafficSharingEnabled(), ());
  TEST(!Framework::LoadTrafficSharingEnabled(), ());
  TEST(!IsReporting(framework), ());

  SetTraffic(framework, true);
  TEST(!framework.IsTrafficSharingEnabled(), ());
  TEST(!IsReporting(framework), ());
}

// Power saving suspends traffic without saving it off: the choice to share stays, reports wait for traffic.
UNIT_TEST(CrowdReporter_SuspendedTrafficKeepsSharingChoice)
{
  ScopedSettings const guard;
  Framework framework({}, false /* loadMaps */);
  SetTraffic(framework, true);
  framework.SetTrafficSharingEnabled(true);
  TEST(IsReporting(framework), ());

  framework.GetTrafficManager().SetEnabled(false);
  TEST(framework.IsTrafficSharingEnabled(), ());
  TEST(!IsReporting(framework), ());

  framework.SetTrafficSharingEnabled(true);
  TEST(framework.IsTrafficSharingEnabled(), ());
  TEST(Framework::LoadTrafficSharingEnabled(), ());
  TEST(!IsReporting(framework), ());

  framework.GetTrafficManager().SetEnabled(true);
  TEST(IsReporting(framework), ());
}

// On start the reporter is on only if both sharing and traffic were saved on.
UNIT_TEST(CrowdReporter_SharingRestoredOnStart)
{
  ScopedSettings const guard;
  Framework::SaveTrafficEnabled(true);
  Framework::SaveTrafficSharingEnabled(true);
  {
    Framework framework({}, false /* loadMaps */);
    TEST(framework.IsTrafficSharingEnabled(), ());
    TEST(IsReporting(framework), ());
  }
  Framework::SaveTrafficSharingEnabled(false);
  {
    Framework framework({}, false /* loadMaps */);
    TEST(!framework.IsTrafficSharingEnabled(), ());
    TEST(!IsReporting(framework), ());
  }
}

UNIT_TEST(CrowdReporter_ReportUrlSetting)
{
  ScopedSettings const guard;
  // What the build has in private.h: nothing by default.
  std::string const builtIn = TRAFFIC_REPORT_BASE_URL;
  TEST_EQUAL(traffic::GetReportBaseUrl(), builtIn, ());
  traffic::SetReportBaseUrl("https://reports.example.org/");
  // A release build uses only the built-in URL; a debug build an override over https, or plain HTTP to this computer.
  TEST_EQUAL(traffic::GetReportBaseUrl(), IF_DEBUG_ELSE("https://reports.example.org/", builtIn), ());
  traffic::SetReportBaseUrl("http://127.0.0.1:8000/");
  TEST_EQUAL(traffic::GetReportBaseUrl(), IF_DEBUG_ELSE("http://127.0.0.1:8000/", builtIn), ());
  traffic::SetReportBaseUrl("http://192.168.1.10:8000/");
  TEST_EQUAL(traffic::GetReportBaseUrl(), builtIn, ());
  traffic::SetReportBaseUrl("ftp://127.0.0.1:8000/");
  TEST_EQUAL(traffic::GetReportBaseUrl(), builtIn, ());
  traffic::SetReportBaseUrl({});
  TEST_EQUAL(traffic::GetReportBaseUrl(), builtIn, ());
}

// A route segment of map 1; |limitKmPH| 0 for none.
routing::RouteSegment MakeRouteSegment(uint32_t featureId, uint32_t segmentIdx, bool forward, uint16_t limitKmPH,
                                       routing::NumMwmId mwmId = 1)
{
  routing::RouteSegment segment(routing::Segment(mwmId, featureId, segmentIdx, forward), {}, {}, {});
  if (limitKmPH != 0)
    segment.SetSpeedLimit(routing::Maxspeed(measurement_utils::Units::Metric, limitKmPH, limitKmPH));
  return segment;
}

time_t constexpr kNow = 1795881600;

UNIT_TEST(CrowdReporter_SegmentLimitIsItsOwn)
{
  std::vector const segments = {MakeRouteSegment(7, 3, true, 90), MakeRouteSegment(7, 4, true, 110)};
  TEST_EQUAL(GetCrowdSegmentLimitKmPH(segments, 0, kNow), 90.0, ());
  TEST_EQUAL(GetCrowdSegmentLimitKmPH(segments, 1, kNow), 110.0, ());
}

// The partial first segment of a rebuilt route has no limit: the road it is on has one.
UNIT_TEST(CrowdReporter_SegmentLimitFromItsRoad)
{
  std::vector const segments = {MakeRouteSegment(7, 3, true, 0), MakeRouteSegment(7, 4, true, 0),
                                MakeRouteSegment(7, 5, true, 100)};
  TEST_EQUAL(GetCrowdSegmentLimitKmPH(segments, 0, kNow), 100.0, ());
  TEST_EQUAL(GetCrowdSegmentLimitKmPH(segments, 1, kNow), 100.0, ());
}

UNIT_TEST(CrowdReporter_SegmentLimitNotFromAnotherRoad)
{
  std::vector const otherFeature = {MakeRouteSegment(7, 3, true, 0), MakeRouteSegment(8, 0, true, 100)};
  TEST_EQUAL(GetCrowdSegmentLimitKmPH(otherFeature, 0, kNow), 0.0, ());

  std::vector const otherDirection = {MakeRouteSegment(7, 3, true, 0), MakeRouteSegment(7, 2, false, 100)};
  TEST_EQUAL(GetCrowdSegmentLimitKmPH(otherDirection, 0, kNow), 0.0, ());

  std::vector const otherMap = {MakeRouteSegment(7, 3, true, 0), MakeRouteSegment(7, 4, true, 100, 2)};
  TEST_EQUAL(GetCrowdSegmentLimitKmPH(otherMap, 0, kNow), 0.0, ());

  // The look-ahead stops at the first segment of another road.
  std::vector const roadBetween = {MakeRouteSegment(7, 3, true, 0), MakeRouteSegment(8, 0, true, 0),
                                   MakeRouteSegment(7, 4, true, 100)};
  TEST_EQUAL(GetCrowdSegmentLimitKmPH(roadBetween, 0, kNow), 0.0, ());
}

// Segments of 100 m; the leg ends with the segment before |endSegmentIdx|.
UNIT_TEST(CrowdReporter_DistToLegEnd)
{
  std::vector<routing::RouteSegment> segments;
  for (uint32_t i = 0; i < 3; ++i)
  {
    segments.push_back(MakeRouteSegment(7, i, true, 100));
    segments.back().SetDistancesAndTime(100.0 * (i + 1), 0.0, 0.0);
  }
  TEST_ALMOST_EQUAL_ABS(GetCrowdDistToLegEndM(segments, 2, 150.0), 50.0, 1e-9, ());
  TEST_ALMOST_EQUAL_ABS(GetCrowdDistToLegEndM(segments, 3, 150.0), 150.0, 1e-9, ());
  // Past it, or no leg: nothing counts.
  TEST_ALMOST_EQUAL_ABS(GetCrowdDistToLegEndM(segments, 1, 150.0), 0.0, 1e-9, ());
  TEST_ALMOST_EQUAL_ABS(GetCrowdDistToLegEndM(segments, 0, 50.0), 0.0, 1e-9, ());
  TEST_ALMOST_EQUAL_ABS(GetCrowdDistToLegEndM(segments, 4, 50.0), 0.0, 1e-9, ());
}

UNIT_TEST(CrowdReporter_SegmentLimitAtTheEnd)
{
  std::vector const segments = {MakeRouteSegment(7, 3, true, 100), MakeRouteSegment(7, 4, true, 0)};
  TEST_EQUAL(GetCrowdSegmentLimitKmPH(segments, 1, kNow), 0.0, ());
  TEST_EQUAL(GetCrowdSegmentLimitKmPH(segments, 2, kNow), 0.0, ());
  TEST_EQUAL(GetCrowdSegmentLimitKmPH({}, 0, kNow), 0.0, ());
}
}  // namespace crowd_reporter_tests
