#include "testing/testing.hpp"

#include "routing/incidents_on_route.hpp"
#include "routing/route.hpp"
#include "routing/segment.hpp"

#include "traffic/incidents.hpp"
#include "traffic/traffic_info.hpp"

#include "geometry/mercator.hpp"
#include "geometry/point_with_altitude.hpp"

#include <vector>

namespace incidents_on_route_tests
{
using namespace routing;
using traffic::Incident;
using traffic::IncidentKind;
using RoadSegmentId = traffic::TrafficInfo::RoadSegmentId;

NumMwmId constexpr kMwm = 3;
double constexpr kEpsM = 0.5;

Segment S(uint32_t featureId, uint32_t segmentIdx, bool forward)
{
  return {kMwm, featureId, segmentIdx, forward};
}

// Where every test route starts.
m2::PointD const kStart(0.0, 0.0);

// After a fake start segment of no length, one route segment per |segments|, each 1 km long, along the x axis:
// route segment k starts at x = k - 1 (1000 (k - 1) m from the beginning) and ends at x = k.
std::vector<RouteSegment> MakeRoute(std::vector<Segment> const & segments)
{
  std::vector<RouteSegment> route;
  route.emplace_back(Segment(kFakeNumMwmId, 0, 0, true), turns::TurnItem(), geometry::PointWithAltitude({0.0, 0.0}, 0),
                     RouteSegment::RoadNameInfo());
  route.back().SetDistancesAndTime(0.0, 0.0, 0.0);
  for (size_t i = 0; i < segments.size(); ++i)
  {
    double const end = static_cast<double>(i + 1);
    route.emplace_back(segments[i], turns::TurnItem(), geometry::PointWithAltitude({end, 0.0}, 0),
                       RouteSegment::RoadNameInfo());
    route.back().SetDistancesAndTime(1000.0 * end, end, 0.0);
  }
  return route;
}

// 7 km: feature 7 forwards, feature 8 against its direction, feature 9 forwards.
std::vector<RouteSegment> const kRoute = MakeRoute(
    {S(7, 0, true), S(7, 1, true), S(7, 2, true), S(8, 4, false), S(8, 3, false), S(8, 2, false), S(9, 0, true)});

Incident MakeIncident(uint32_t featureId, uint16_t segmentIdx, bool forward, double x,
                      IncidentKind kind = IncidentKind::Crash)
{
  Incident incident;
  incident.m_kind = kind;
  incident.m_position = mercator::ToLatLon({x, 0.0});
  incident.m_segment = RoadSegmentId(featureId, segmentIdx,
                                     forward ? RoadSegmentId::kForwardDirection : RoadSegmentId::kReverseDirection);
  incident.m_lanes = {0, 0, 2};
  return incident;
}

IncidentsBySegment Table(std::vector<Incident> const & incidents)
{
  IncidentsBySegment table;
  SetIncidentsOfMwm(kMwm, incidents, table);
  return table;
}

double DistanceAhead(IncidentsBySegment const & table, double passedM)
{
  auto const ahead = FindIncidentAhead(kRoute, kStart, passedM, table);
  TEST(ahead, (passedM));
  return ahead->m_distanceM;
}

UNIT_TEST(IncidentsOnRoute_Ahead)
{
  auto incident = MakeIncident(7, 1, true /* forward */, 1.5, IncidentKind::Roadwork);
  incident.m_closesRoad = true;
  auto const ahead = FindIncidentAhead(kRoute, kStart, 200.0, Table({incident}));
  TEST(ahead, ());
  TEST_EQUAL(ahead->m_kind, IncidentKind::Roadwork, ());
  TEST_ALMOST_EQUAL_ABS(ahead->m_distanceM, 1300.0, kEpsM, ());
  TEST_EQUAL(ahead->m_lanes, std::vector<uint8_t>({0, 0, 2}), ());
  TEST(ahead->m_closesRoad, ());

  // The route takes feature 8 against its direction, so the incident on its reverse direction is on the route.
  TEST_ALMOST_EQUAL_ABS(DistanceAhead(Table({MakeIncident(8, 3, false /* forward */, 4.25)}), 0.0), 4250.0, kEpsM, ());

  // A point beside the segment is projected on it; one beyond its ends is put at the nearest end.
  TEST_ALMOST_EQUAL_ABS(DistanceAhead(Table({MakeIncident(7, 1, true, 1.5)}), 0.0), 1500.0, kEpsM, ());
  TEST_ALMOST_EQUAL_ABS(DistanceAhead(Table({MakeIncident(7, 1, true, 0.5)}), 0.0), 1000.0, kEpsM, ());
  TEST_ALMOST_EQUAL_ABS(DistanceAhead(Table({MakeIncident(7, 1, true, 2.7)}), 0.0), 2000.0, kEpsM, ());
}

UNIT_TEST(IncidentsOnRoute_Passed)
{
  auto const table = Table({MakeIncident(7, 1, true, 1.5)});
  TEST_ALMOST_EQUAL_ABS(DistanceAhead(table, 1490.0), 10.0, kEpsM, ());
  // Within the margin after it, it is still there, at no distance.
  TEST_ALMOST_EQUAL_ABS(DistanceAhead(table, 1500.0 + kIncidentPassedMarginM - 1.0), 0.0, 1e-9, ());
  TEST(!FindIncidentAhead(kRoute, kStart, 1500.0 + kIncidentPassedMarginM + 1.0, table), ());
  TEST(!FindIncidentAhead(kRoute, kStart, 5000.0, table), ());
}

UNIT_TEST(IncidentsOnRoute_OppositeDirection)
{
  TEST(!FindIncidentAhead(kRoute, kStart, 0.0, Table({MakeIncident(7, 1, false /* forward */, 1.5)})), ());
  TEST(!FindIncidentAhead(kRoute, kStart, 0.0, Table({MakeIncident(8, 3, true /* forward */, 4.5)})), ());
}

UNIT_TEST(IncidentsOnRoute_BeyondLookAhead)
{
  auto const table = Table({MakeIncident(9, 0, true, 6.5)});
  TEST(!FindIncidentAhead(kRoute, kStart, 0.0, table), ());
  TEST(!FindIncidentAhead(kRoute, kStart, 1400.0, table), ());
  TEST_ALMOST_EQUAL_ABS(DistanceAhead(table, 1600.0), 4900.0, kEpsM, ());
  TEST(!FindIncidentAhead(kRoute, kStart, 1600.0, table, 4000.0 /* lookAheadM */), ());
}

UNIT_TEST(IncidentsOnRoute_TwoIncidents)
{
  auto const nearer = MakeIncident(7, 1, true, 1.5, IncidentKind::Stall);
  auto const farther = MakeIncident(8, 4, false, 3.2, IncidentKind::Hazard);
  for (auto const & table : {Table({nearer, farther}), Table({farther, nearer})})
  {
    auto const ahead = FindIncidentAhead(kRoute, kStart, 0.0, table);
    TEST(ahead, ());
    TEST_EQUAL(ahead->m_kind, IncidentKind::Stall, ());
    TEST_ALMOST_EQUAL_ABS(ahead->m_distanceM, 1500.0, kEpsM, ());

    // Once the first is passed, the second.
    auto const next = FindIncidentAhead(kRoute, kStart, 1600.0, table);
    TEST(next, ());
    TEST_EQUAL(next->m_kind, IncidentKind::Hazard, ());
    TEST_ALMOST_EQUAL_ABS(next->m_distanceM, 1600.0, kEpsM, ());
  }

  // Two on one segment: the nearer of them.
  auto const ahead = FindIncidentAhead(
      kRoute, kStart, 0.0,
      Table({MakeIncident(7, 2, true, 2.8, IncidentKind::Crash), MakeIncident(7, 2, true, 2.3, IncidentKind::Hazard)}));
  TEST(ahead, ());
  TEST_EQUAL(ahead->m_kind, IncidentKind::Hazard, ());
  TEST_ALMOST_EQUAL_ABS(ahead->m_distanceM, 2300.0, kEpsM, ());
}

// A route rebuilt from a position on a road may start with a part of a real segment. An incident on that part is
// placed where it is, so it is gone once the car has passed it, not when the segment ends.
UNIT_TEST(IncidentsOnRoute_OnTheFirstSegment)
{
  std::vector<RouteSegment> route;
  route.emplace_back(S(7, 0, true), turns::TurnItem(), geometry::PointWithAltitude({1.0, 0.0}, 0),
                     RouteSegment::RoadNameInfo());
  route.back().SetDistancesAndTime(1000.0, 1.0, 0.0);
  route.emplace_back(S(7, 1, true), turns::TurnItem(), geometry::PointWithAltitude({2.0, 0.0}, 0),
                     RouteSegment::RoadNameInfo());
  route.back().SetDistancesAndTime(2000.0, 2.0, 0.0);

  auto const table = Table({MakeIncident(7, 0, true, 0.2)});
  auto const ahead = FindIncidentAhead(route, kStart, 100.0, table);
  TEST(ahead, ());
  TEST_ALMOST_EQUAL_ABS(ahead->m_distanceM, 100.0, kEpsM, ());
  TEST(!FindIncidentAhead(route, kStart, 600.0, table), ());
}

UNIT_TEST(IncidentsOnRoute_RouteWithoutTheSegment)
{
  // Another feature, another segment of a feature on the route, the same segment in another map.
  TEST(!FindIncidentAhead(kRoute, kStart, 0.0, Table({MakeIncident(99, 0, true, 1.5), MakeIncident(7, 5, true, 1.5)})),
       ());
  IncidentsBySegment otherMwm;
  SetIncidentsOfMwm(kMwm + 1, {MakeIncident(7, 1, true, 1.5)}, otherMwm);
  TEST(!FindIncidentAhead(kRoute, kStart, 0.0, otherMwm), ());
  TEST(!FindIncidentAhead({}, kStart, 0.0, Table({MakeIncident(7, 1, true, 1.5)})), ());
}

UNIT_TEST(IncidentsOnRoute_WithoutASegmentIsNotOnTheRoute)
{
  auto point = MakeIncident(7, 1, true, 1.5);
  point.m_segment.reset();
  auto const table = Table({point});
  TEST(table.empty(), ());
  TEST(!FindIncidentAhead(kRoute, kStart, 0.0, table), ());
}

UNIT_TEST(IncidentsOnRoute_SetIncidentsOfMwmReplacesThatMwm)
{
  IncidentsBySegment table;
  SetIncidentsOfMwm(kMwm, {MakeIncident(7, 1, true, 1.5), MakeIncident(7, 1, true, 1.6)}, table);
  SetIncidentsOfMwm(kMwm + 1, {MakeIncident(7, 1, true, 1.5)}, table);
  TEST_EQUAL(table.size(), 3, ());
  TEST_EQUAL(table.count(S(7, 1, true)), 2, ());

  auto const & [segment, incident] = *table.find(S(7, 1, true));
  TEST_EQUAL(segment, S(7, 1, true), ());
  TEST_EQUAL(incident.m_kind, IncidentKind::Crash, ());
  TEST_EQUAL(incident.m_lanes, std::vector<uint8_t>({0, 0, 2}), ());
  TEST(!incident.m_closesRoad, ());
  TEST(AlmostEqualAbs(incident.m_point, m2::PointD(1.5, 0.0), 1e-9) ||
           AlmostEqualAbs(incident.m_point, m2::PointD(1.6, 0.0), 1e-9),
       (incident.m_point));

  SetIncidentsOfMwm(kMwm, {MakeIncident(8, 3, false, 4.5)}, table);
  TEST_EQUAL(table.size(), 2, ());
  TEST_EQUAL(table.count(S(7, 1, true)), 0, ());
  TEST_EQUAL(table.count(S(8, 3, false)), 1, ());
  TEST_EQUAL(table.count(Segment(kMwm + 1, 7, 1, true)), 1, ());

  SetIncidentsOfMwm(kMwm + 1, {}, table);
  TEST_EQUAL(table.size(), 1, ());
  SetIncidentsOfMwm(kMwm, {}, table);
  TEST(table.empty(), ());
}
}  // namespace incidents_on_route_tests
