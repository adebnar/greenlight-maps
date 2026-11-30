#include "testing/testing.hpp"

#include "routing/route.hpp"
#include "routing/routing_helpers.hpp"
#include "routing/turns.hpp"

#include "routing/routing_tests/tools.hpp"

#include "traffic/speed_groups.hpp"

#include "platform/location.hpp"

#include "geometry/mercator.hpp"
#include "geometry/point2d.hpp"
#include "geometry/point_with_altitude.hpp"

#include <string>
#include <vector>

namespace route_tests
{
using namespace routing;
using namespace std;

// For all test geometry: geometry[0] == geometry[1], since info about 1st point will be lost.
static vector<m2::PointD> const kTestGeometry = {{0, 0}, {0, 0}, {1, 1}, {1, 2}, {1, 3}, {1, 4}};
static vector<Segment> const kTestSegments = {
    {0, 0, 0, true}, {0, 0, 1, true}, {0, 0, 2, true}, {0, 0, 3, true}, {0, 0, 4, true}};
static vector<turns::TurnItem> const kTestTurns({turns::TurnItem(1, turns::CarDirection::None),
                                                 turns::TurnItem(2, turns::CarDirection::TurnLeft),
                                                 turns::TurnItem(3, turns::CarDirection::TurnRight),
                                                 turns::TurnItem(4, turns::CarDirection::None),
                                                 turns::TurnItem(5, turns::CarDirection::ReachedYourDestination)});
static vector<double> const kTestTimes = {0.0, 7.0, 10.0, 19.0, 20.0};
static vector<RouteSegment::RoadNameInfo> const kTestNames = {{"Street0"}, {"Street1"}, {"Street2"}, {""}, {"Street3"}};

void GetTestRouteSegments(vector<m2::PointD> const & routePoints, vector<turns::TurnItem> const & turns,
                          vector<RouteSegment::RoadNameInfo> const & streets, vector<double> const & times,
                          vector<RouteSegment> & routeSegments)
{
  RouteSegmentsFrom({}, routePoints, turns, streets, routeSegments);
  FillSegmentInfo(kTestTimes, routeSegments);
}

location::GpsInfo GetGps(double x, double y)
{
  location::GpsInfo info;
  info.m_latitude = mercator::YToLat(y);
  info.m_longitude = mercator::XToLon(x);
  info.m_horizontalAccuracy = 2;
  return info;
}

vector<vector<Segment>> const GetSegments()
{
  auto const segmentsAllReal = kTestSegments;
  vector<Segment> const segmentsAllFake = {{kFakeNumMwmId, 0, 0, true},
                                           {kFakeNumMwmId, 0, 1, true},
                                           {kFakeNumMwmId, 0, 2, true},
                                           {kFakeNumMwmId, 0, 3, true},
                                           {kFakeNumMwmId, 0, 4, true}};
  vector<Segment> const segmentsFakeHeadAndTail = {
      {kFakeNumMwmId, 0, 0, true}, {0, 0, 1, true}, {0, 0, 2, true}, {0, 0, 3, true}, {kFakeNumMwmId, 0, 4, true}};
  return {segmentsAllReal, segmentsFakeHeadAndTail, segmentsAllFake};
}

UNIT_TEST(RouteAltitudeProfileIncludesFirstNonemptySubrouteStart)
{
  geometry::PointWithAltitude const finish({19.001, 0}, 110);
  geometry::PointWithAltitude const passed({18.999, 0}, geometry::kInvalidAltitude);
  Route route;
  m2::PointD const points[] = {{19, 0}, finish.GetPoint()};
  route.SetGeometry(std::begin(points), std::end(points));
  vector<RouteSegment> segments;
  segments.emplace_back(Segment(), turns::TurnItem(), finish, RouteSegment::RoadNameInfo{});
  route.SetRouteSegments(std::move(segments));

  for (auto const altitude : {geometry::kInvalidAltitude, geometry::Altitude{0}})
  {
    geometry::PointWithAltitude const start({19, 0}, altitude);
    route.SetSubroutes(vector<Route::SubrouteAttrs>{{passed, start, 0, 0}, {start, finish, 0, 1}}, 1);
    TEST(route.IsValid(), ());
    TEST_EQUAL(route.HaveAltitudes(), altitude == 0, ());
    geometry::Altitudes altitudes;
    route.GetAltitudes(altitudes);
    TEST_EQUAL(altitudes, (geometry::Altitudes{altitude, 110}), ());
  }
}

UNIT_TEST(FinshRouteOnSomeDistanceToTheFinishPointTest)
{
  for (auto const vehicleType : {VehicleType::Car, VehicleType::Bicycle, VehicleType::Pedestrian, VehicleType::Transit})
  {
    auto const settings = GetRoutingSettings(vehicleType);
    for (auto const & segments : GetSegments())
    {
      Route route;
      route.SetRoutingSettings(settings);

      vector<RouteSegment> routeSegments;
      RouteSegmentsFrom(segments, kTestGeometry, kTestTurns, {}, routeSegments);
      FillSegmentInfo(kTestTimes, routeSegments);
      route.SetRouteSegments(std::move(routeSegments));

      route.SetGeometry(kTestGeometry.begin(), kTestGeometry.end());
      route.SetSubroutes(vector<Route::SubrouteAttrs>(
          {Route::SubrouteAttrs(geometry::PointWithAltitude(kTestGeometry.front(), geometry::kDefaultAltitudeMeters),
                                geometry::PointWithAltitude(kTestGeometry.back(), geometry::kDefaultAltitudeMeters), 0,
                                kTestSegments.size())}));

      // The route should be finished at some distance to the finish point.
      double const distToFinish = settings.m_finishToleranceM;

      route.MoveIterator(GetGps(kTestGeometry.back().x, kTestGeometry.back().y - 0.1));
      TEST(!route.IsSubroutePassed(0), ());
      TEST_GREATER(route.GetCurrentDistanceToEndMeters(), distToFinish, ());

      route.MoveIterator(GetGps(kTestGeometry.back().x, kTestGeometry.back().y - 0.02));
      TEST(!route.IsSubroutePassed(0), ());
      TEST_GREATER(route.GetCurrentDistanceToEndMeters(), distToFinish, ());

      // Finish tolerance value for cars is greater then for other vehicle types.
      // The iterator for other types should be moved closer to the finish point.
      if (vehicleType == VehicleType::Car)
        route.MoveIterator(GetGps(kTestGeometry.back().x, kTestGeometry.back().y - 0.00014));
      else
        route.MoveIterator(GetGps(kTestGeometry.back().x, kTestGeometry.back().y - 0.00011));

      TEST(route.IsSubroutePassed(0), ());
      TEST_LESS(route.GetCurrentDistanceToEndMeters(), distToFinish, ());
    }
  }
}

UNIT_TEST(DistanceAndTimeToCurrentTurnTest)
{
  // |curTurn.m_index| is an index of the point of |curTurn| at polyline |route.m_poly|.

  Route route;
  vector<RouteSegment> routeSegments;
  GetTestRouteSegments(kTestGeometry, kTestTurns, {}, kTestTimes, routeSegments);
  route.SetGeometry(kTestGeometry.begin(), kTestGeometry.end());
  vector<turns::TurnItem> turns(kTestTurns);

  route.SetRouteSegments(std::move(routeSegments));

  double distance;
  turns::TurnItem turn;

  {
    // Initial point.
    auto pos = kTestGeometry[0];

    route.GetNearestTurn(distance, turn);
    size_t currentTurnIndex = 2;  // Turn with m_index == 1 is None.
    TEST_ALMOST_EQUAL_ABS(distance, mercator::DistanceOnEarth(pos, kTestGeometry[currentTurnIndex]), 0.1, ());
    TEST_EQUAL(turn, kTestTurns[currentTurnIndex - 1], ());

    double timePassed = 0;

    double time = route.GetCurrentTimeToEndSec();
    TEST_ALMOST_EQUAL_ABS(time, kTestTimes[4] - timePassed, 0.1, ());

    time = route.GetCurrentTimeToNearestTurnSec();
    TEST_ALMOST_EQUAL_ABS(time, kTestTimes[currentTurnIndex - 1] - timePassed, 0.1, ());
  }
  {
    // Move between points 1 and 2.
    auto const pos = (kTestGeometry[1] + kTestGeometry[2]) / 2;
    route.MoveIterator(GetGps(pos.x, pos.y));

    route.GetNearestTurn(distance, turn);
    size_t const currentTurnIndex = 2;
    TEST_ALMOST_EQUAL_ABS(distance, mercator::DistanceOnEarth(pos, kTestGeometry[currentTurnIndex]), 0.1, ());
    TEST_EQUAL(turn, kTestTurns[currentTurnIndex - 1], ());

    double const timePassed = (kTestTimes[1 - 1] + kTestTimes[2 - 1]) / 2;

    double time = route.GetCurrentTimeToEndSec();
    TEST_ALMOST_EQUAL_ABS(time, kTestTimes[4] - timePassed, 0.1, ());

    time = route.GetCurrentTimeToNearestTurnSec();
    TEST_ALMOST_EQUAL_ABS(time, kTestTimes[currentTurnIndex - 1] - timePassed, 0.1, ());
  }
  {
    // Move between points 2 and 3.
    auto const pos = kTestGeometry[2] * 0.8 + kTestGeometry[3] * 0.2;
    route.MoveIterator(GetGps(pos.x, pos.y));

    route.GetNearestTurn(distance, turn);
    size_t const currentTurnIndex = 3;
    TEST_ALMOST_EQUAL_ABS(distance, mercator::DistanceOnEarth(pos, kTestGeometry[currentTurnIndex]), 0.1, ());
    TEST_EQUAL(turn, kTestTurns[currentTurnIndex - 1], ());

    double const timePassed = 0.8 * kTestTimes[2 - 1] + 0.2 * kTestTimes[3 - 1];

    double time = route.GetCurrentTimeToEndSec();
    TEST_ALMOST_EQUAL_ABS(time, kTestTimes[4] - timePassed, 0.1, ());

    time = route.GetCurrentTimeToNearestTurnSec();
    TEST_ALMOST_EQUAL_ABS(time, kTestTimes[currentTurnIndex - 1] - timePassed, 0.1, ());
  }
  {
    // Move between points 3 and 4.
    auto const pos = kTestGeometry[3] * 0.3 + kTestGeometry[4] * 0.7;
    route.MoveIterator(GetGps(pos.x, pos.y));

    route.GetNearestTurn(distance, turn);
    size_t const currentTurnIndex = 5;  // Turn with m_index == 4 is None.
    TEST_ALMOST_EQUAL_ABS(distance, mercator::DistanceOnEarth(pos, kTestGeometry[currentTurnIndex]), 0.1, ());
    TEST_EQUAL(turn, kTestTurns[currentTurnIndex - 1], ());

    double const timePassed = 0.3 * kTestTimes[3 - 1] + 0.7 * kTestTimes[4 - 1];

    double time = route.GetCurrentTimeToEndSec();
    TEST_ALMOST_EQUAL_ABS(time, kTestTimes[4] - timePassed, 0.1, ());

    time = route.GetCurrentTimeToNearestTurnSec();
    TEST_ALMOST_EQUAL_ABS(time, kTestTimes[currentTurnIndex - 1] - timePassed, 0.1, ());
  }
}

UNIT_TEST(NextTurnTest)
{
  Route route;
  vector<RouteSegment> routeSegments;
  GetTestRouteSegments(kTestGeometry, kTestTurns, {}, {}, routeSegments);
  route.SetRouteSegments(std::move(routeSegments));
  route.SetGeometry(kTestGeometry.begin(), kTestGeometry.end());

  double distance, nextDistance;
  turns::TurnItem turn, nextTurn;

  {
    // Initial point.
    size_t const currentTurnIndex = 2;  // Turn with m_index == 1 is None.
    route.GetNearestTurn(distance, turn);
    TEST_EQUAL(turn, kTestTurns[currentTurnIndex - 1], ());

    size_t const nextTurnIndex = 3;
    route.GetNextTurn(nextDistance, nextTurn);
    TEST_EQUAL(nextTurn, kTestTurns[nextTurnIndex - 1], ());
  }
  {
    // Move between points 1 and 2.
    auto const pos = (kTestGeometry[1] + kTestGeometry[2]) / 2;
    route.MoveIterator(GetGps(pos.x, pos.y));

    size_t const currentTurnIndex = 2;
    route.GetNearestTurn(distance, turn);
    TEST_EQUAL(turn, kTestTurns[currentTurnIndex - 1], ());

    size_t const nextTurnIndex = 3;
    route.GetNextTurn(nextDistance, nextTurn);
    TEST_EQUAL(nextTurn, kTestTurns[nextTurnIndex - 1], ());
  }
  {
    // Move between points 3 and 4.
    auto const pos = (kTestGeometry[3] + kTestGeometry[4]) / 2;
    route.MoveIterator(GetGps(pos.x, pos.y));

    size_t const currentTurnIndex = 5;  // Turn with m_index == 4 is None.
    route.GetNearestTurn(distance, turn);
    TEST_EQUAL(turn, kTestTurns[currentTurnIndex - 1], ());

    // nextTurn is absent.
    route.GetNextTurn(nextDistance, nextTurn);
    TEST_EQUAL(nextTurn, turns::TurnItem(), ());
  }
}

UNIT_TEST(NextTurnsTest)
{
  Route route;
  route.SetGeometry(kTestGeometry.begin(), kTestGeometry.end());
  vector<RouteSegment> routeSegments;
  GetTestRouteSegments(kTestGeometry, kTestTurns, {}, {}, routeSegments);
  route.SetRouteSegments(std::move(routeSegments));

  vector<turns::TurnItem> turns(kTestTurns);
  vector<turns::TurnItemDist> turnsDist;

  {
    // Initial point.
    auto const pos = kTestGeometry[0];

    size_t const currentTurnIndex = 2;  // Turn with m_index == 1 is None.
    size_t const nextTurnIndex = 3;
    TEST(route.GetNextTurns(turnsDist), ());
    TEST_EQUAL(turnsDist.size(), 2, ());
    double const firstSegLenM = mercator::DistanceOnEarth(pos, kTestGeometry[currentTurnIndex]);
    double const secondSegLenM =
        mercator::DistanceOnEarth(kTestGeometry[currentTurnIndex], kTestGeometry[nextTurnIndex]);
    TEST_EQUAL(turnsDist[0].m_turnItem, kTestTurns[currentTurnIndex - 1], ());
    TEST_EQUAL(turnsDist[1].m_turnItem, kTestTurns[nextTurnIndex - 1], ());
    TEST_ALMOST_EQUAL_ABS(turnsDist[0].m_distMeters, firstSegLenM, 0.1, ());
    TEST_ALMOST_EQUAL_ABS(turnsDist[1].m_distMeters, firstSegLenM + secondSegLenM, 0.1, ());
  }
  {
    // Move between points 1 and 2.
    auto const pos = (kTestGeometry[1] + kTestGeometry[2]) / 2;
    route.MoveIterator(GetGps(pos.x, pos.y));

    size_t const currentTurnIndex = 2;
    size_t const nextTurnIndex = 3;
    TEST(route.GetNextTurns(turnsDist), ());
    TEST_EQUAL(turnsDist.size(), 2, ());
    double const firstSegLenM = mercator::DistanceOnEarth(pos, kTestGeometry[currentTurnIndex]);
    double const secondSegLenM =
        mercator::DistanceOnEarth(kTestGeometry[currentTurnIndex], kTestGeometry[nextTurnIndex]);
    TEST_EQUAL(turnsDist[0].m_turnItem, kTestTurns[currentTurnIndex - 1], ());
    TEST_EQUAL(turnsDist[1].m_turnItem, kTestTurns[nextTurnIndex - 1], ());
    TEST_ALMOST_EQUAL_ABS(turnsDist[0].m_distMeters, firstSegLenM, 0.1, ());
    TEST_ALMOST_EQUAL_ABS(turnsDist[1].m_distMeters, firstSegLenM + secondSegLenM, 0.1, ());
  }
  {
    // Move between points 2 and 3.
    auto const pos = (kTestGeometry[2] + kTestGeometry[3]) / 2;
    route.MoveIterator(GetGps(pos.x, pos.y));

    size_t const currentTurnIndex = 3;
    size_t const nextTurnIndex = 5;  // Turn with m_index == 4 is None.
    TEST(route.GetNextTurns(turnsDist), ());
    TEST_EQUAL(turnsDist.size(), 2, ());
    double const firstSegLenM = mercator::DistanceOnEarth(pos, kTestGeometry[currentTurnIndex]);
    double const secondSegLenM =
        mercator::DistanceOnEarth(kTestGeometry[currentTurnIndex], kTestGeometry[nextTurnIndex]);
    TEST_EQUAL(turnsDist[0].m_turnItem, kTestTurns[currentTurnIndex - 1], ());
    TEST_EQUAL(turnsDist[1].m_turnItem, kTestTurns[nextTurnIndex - 1], ());
    TEST_ALMOST_EQUAL_ABS(turnsDist[0].m_distMeters, firstSegLenM, 0.1, ());
    TEST_ALMOST_EQUAL_ABS(turnsDist[1].m_distMeters, firstSegLenM + secondSegLenM, 0.1, ());
  }
  {
    // Move between points 3 and 4.
    auto const pos = (kTestGeometry[3] + kTestGeometry[4]) / 2;
    route.MoveIterator(GetGps(pos.x, pos.y));

    size_t const currentTurnIndex = 5;  // Turn with m_index == 4 is None.
    // nextTurn is absent.
    TEST(route.GetNextTurns(turnsDist), ());
    double const firstSegLenM = mercator::DistanceOnEarth(pos, kTestGeometry[currentTurnIndex]);
    TEST_EQUAL(turnsDist[0].m_turnItem, kTestTurns[currentTurnIndex - 1], ());
    TEST_ALMOST_EQUAL_ABS(turnsDist[0].m_distMeters, firstSegLenM, 0.1, ());
  }
}

//   0.0002          *--------*
//                   |        |
//                   |        |
//        Finish     |        |
//   0.0001  *----------------*
//                   |
//                   |
//                   |
//        0          * Start
//           0  0.0001    0.0002
//
UNIT_TEST(SelfIntersectedRouteMatchingTest)
{
  vector<m2::PointD> const kRouteGeometry = {{0.0001, 0.0},    {0.0001, 0.0},    {0.0001, 0.0002},
                                             {0.0002, 0.0002}, {0.0002, 0.0001}, {0.0, 0.0001}};
  double constexpr kRoundingErrorMeters = 0.001;

  Route route;
  route.SetGeometry(kRouteGeometry.begin(), kRouteGeometry.end());

  vector<RouteSegment> routeSegments;
  GetTestRouteSegments(kRouteGeometry, {}, {}, {}, routeSegments);
  route.SetRouteSegments(std::move(routeSegments));

  auto const testMachedPos =
      [&](location::GpsInfo const & pos, location::GpsInfo const & expectedMatchingPos, size_t expectedIndexInRoute)
  {
    location::RouteMatchingInfo routeMatchingInfo;
    route.MoveIterator(pos);
    location::GpsInfo matchedPos = pos;
    route.MatchLocationToRoute(matchedPos, routeMatchingInfo);
    TEST_LESS(mercator::DistanceOnEarth(m2::PointD(matchedPos.m_latitude, matchedPos.m_longitude),
                                        m2::PointD(expectedMatchingPos.m_latitude, expectedMatchingPos.m_longitude)),
              kRoundingErrorMeters, ());
    TEST_EQUAL(max(size_t(1), routeMatchingInfo.GetIndexInRoute()), expectedIndexInRoute, ());
  };

  // Moving along the route from start point.
  location::GpsInfo const pos1(GetGps(0.0001, 0.0));
  testMachedPos(pos1, pos1, 1 /* expectedIndexInRoute */);
  location::GpsInfo const pos2(GetGps(0.0001, 0.00005));
  testMachedPos(pos2, pos2, 1 /* expectedIndexInRoute */);

  // Moving around the self intersection and checking that position is matched to the first segment of the route.
  location::GpsInfo const selfIntersectionPos(GetGps(0.0001, 0.0001));
  location::GpsInfo const pos3(GetGps(0.00005, 0.0001));
  testMachedPos(pos3, selfIntersectionPos, 1 /* expectedIndexInRoute */);
  location::GpsInfo const pos4(GetGps(0.00015, 0.0001));
  testMachedPos(pos4, selfIntersectionPos, 1 /* expectedIndexInRoute */);

  // Continue moving along the route.
  location::GpsInfo const pos5(GetGps(0.00011, 0.0002));
  testMachedPos(pos5, pos5, 2 /* expectedIndexInRoute */);
  location::GpsInfo const pos6(GetGps(0.0002, 0.00019));
  testMachedPos(pos6, pos6, 3 /* expectedIndexInRoute */);
  location::GpsInfo const pos7(GetGps(0.00019, 0.0001));
  testMachedPos(pos7, pos7, 4 /* expectedIndexInRoute */);

  // Moving around the self intersection and checking that position is matched to the last segment of the route.
  location::GpsInfo const pos8(GetGps(0.0001, 0.00005));
  testMachedPos(pos8, selfIntersectionPos, 4 /* expectedIndexInRoute */);
  location::GpsInfo const pos9(GetGps(0.0001, 0.00015));
  testMachedPos(pos9, selfIntersectionPos, 4 /* expectedIndexInRoute */);
}

UNIT_TEST(RouteNameTest)
{
  Route route;

  route.SetGeometry(kTestGeometry.begin(), kTestGeometry.end());
  vector<RouteSegment> routeSegments;
  GetTestRouteSegments(kTestGeometry, kTestTurns, kTestNames, {}, routeSegments);
  route.SetRouteSegments(std::move(routeSegments));

  RouteSegment::RoadNameInfo roadNameInfo;
  route.GetCurrentStreetName(roadNameInfo);
  TEST_EQUAL(roadNameInfo.m_name, "Street0", (roadNameInfo.m_name));

  route.GetClosestStreetNameAfterIdx(1, roadNameInfo);
  TEST_EQUAL(roadNameInfo.m_name, "Street1", (roadNameInfo.m_name));

  route.GetClosestStreetNameAfterIdx(2, roadNameInfo);
  TEST_EQUAL(roadNameInfo.m_name, "Street2", (roadNameInfo.m_name));

  route.GetClosestStreetNameAfterIdx(3, roadNameInfo);
  TEST_EQUAL(roadNameInfo.m_name, "Street3", (roadNameInfo.m_name));

  route.GetClosestStreetNameAfterIdx(4, roadNameInfo);
  TEST_EQUAL(roadNameInfo.m_name, "Street3", (roadNameInfo.m_name));

  location::GpsInfo const pos(GetGps(1.0, 2.0));
  route.MoveIterator(pos);
  route.GetCurrentStreetName(roadNameInfo);
  TEST_EQUAL(roadNameInfo.m_name, "Street2", (roadNameInfo.m_name));
}

// Builds a Route whose junctions sit at the given path points along the equator. |path[0]| must
// equal |path[1]| per FillSegmentInfo's convention (segment 0 carries dist=0). One Segment per
// (path.size()-1).
Route MakeRoute(vector<m2::PointD> const & path, vector<Segment> const & segments)
{
  CHECK_EQUAL(path.size(), segments.size() + 1, ());
  Route r;
  vector<RouteSegment> segs;
  RouteSegmentsFrom(segments, path, {}, {}, segs);
  FillSegmentInfo(vector<double>(segments.size(), 0.0), segs);
  r.SetRouteSegments(std::move(segs));
  r.SetSubroutes(vector<Route::SubrouteAttrs>{Route::SubrouteAttrs(
      geometry::PointWithAltitude(path.front(), geometry::kDefaultAltitudeMeters),
      geometry::PointWithAltitude(path.back(), geometry::kDefaultAltitudeMeters), 0, segments.size())});
  return r;
}

UNIT_TEST(RouteBase_PromoteWithLeadingEmptySubroute)
{
  m2::PointD const oldStart = {0, 0};
  m2::PointD const routeStart = {0.01, 0};
  m2::PointD const checkpoint = {0.011, 0};
  m2::PointD const finish = {0.012, 0};
  vector<m2::PointD> const path = {routeStart, routeStart, checkpoint, checkpoint, finish};
  vector<Segment> segments;
  for (uint32_t i = 0; i < path.size() - 1; ++i)
    segments.emplace_back(0, 0, i, true);

  auto source = MakeRoute(path, segments);
  auto const withAltitude = [](m2::PointD const & point)
  { return geometry::PointWithAltitude(point, geometry::kDefaultAltitudeMeters); };
  // Rebuilds retain passed checkpoints as empty subroutes. Advancing once more changes currentIdx
  // without removing the earlier route segments, so neither front() nor currentIdx is the geometry origin.
  source.SetSubroutes(
      vector<Route::SubrouteAttrs>{{withAltitude(oldStart), withAltitude(routeStart), 0, 0},
                                   {withAltitude(routeStart), withAltitude(checkpoint), 0, 2},
                                   {withAltitude(checkpoint), withAltitude(finish), 2, segments.size()}},
      2);

  Route route(static_cast<RouteBase const &>(source));
  TEST_EQUAL(route.GetCurrentSubrouteIdx(), 2, ());
  TEST(route.IsSubroutePassed(0), ());
  TEST(route.MoveIterator(GetGps(checkpoint.x, checkpoint.y)), ());
  TEST(!route.IsSubroutePassed(2), ());
  TEST_EQUAL(route.GetPoly().GetPoints(), path, (route.GetPoly().GetPoints()));

  vector<m2::PointD> points;
  source.ForEachPoint([&points](geometry::PointWithAltitude const & point) { points.push_back(point.GetPoint()); });
  TEST_EQUAL(points, path, (points));
  auto const midpoint = source.GetMidpoint(0, 0);
  TEST_EQUAL(midpoint, routeStart, (midpoint));
}

// 10 unit-length segments along the equator with junctions at (0..9, 0). The first FillSegmentInfo
// segment carries dist=0 (the path convention duplicates path[0]==path[1]) so the total geodesic
// length is 9 deg of longitude. The midpoint by distance lands at the (4.5, 0) interpolation
// between junctions (4, 0) and (5, 0).
UNIT_TEST(RouteBase_GetMidpoint_Whole)
{
  vector<m2::PointD> path = {{0, 0}, {0, 0}, {1, 0}, {2, 0}, {3, 0}, {4, 0}, {5, 0}, {6, 0}, {7, 0}, {8, 0}, {9, 0}};
  vector<Segment> segs;
  for (uint32_t i = 0; i < 10; ++i)
    segs.emplace_back(0, 0, i, true);

  auto const route = MakeRoute(path, segs);
  auto const mid = route.GetMidpoint();
  TEST_ALMOST_EQUAL_ABS(mid.x, 4.5, 1e-6, (mid));
  TEST_ALMOST_EQUAL_ABS(mid.y, 0.0, 1e-6, (mid));
}

// Subrange [3, 6] covers segments whose junctions span x = 3..6 (with the run start at segment 3's
// "previous junction" = (2, 0)). Midpoint by distance falls at (4, 0).
UNIT_TEST(RouteBase_GetMidpoint_Subrange)
{
  vector<m2::PointD> path = {{0, 0}, {0, 0}, {1, 0}, {2, 0}, {3, 0}, {4, 0}, {5, 0}, {6, 0}, {7, 0}, {8, 0}, {9, 0}};
  vector<Segment> segs;
  for (uint32_t i = 0; i < 10; ++i)
    segs.emplace_back(0, 0, i, true);

  auto const route = MakeRoute(path, segs);
  auto const mid = route.GetMidpoint(3, 6);
  TEST_ALMOST_EQUAL_ABS(mid.x, 4.0, 1e-6, (mid));
  TEST_ALMOST_EQUAL_ABS(mid.y, 0.0, 1e-6, (mid));
}

// Same featureId set on both sides → every segment matches → no divergence → nullopt.
UNIT_TEST(RouteBase_FindMaxDiffMidpoint_NoDiff)
{
  vector<m2::PointD> path = {{0, 0}, {0, 0}, {1, 0}, {2, 0}, {3, 0}, {4, 0}};
  vector<Segment> segs;
  for (uint32_t i = 0; i < 5; ++i)
    segs.emplace_back(0, 0, i, true);

  auto const route = MakeRoute(path, segs);
  TEST(!route.FindMaxDiffMidpoint(route.GetRouteSegments()).has_value(), ());
}

// 30-segment route; only segment 15 diverges → ~1/29 ≈ 3.4% of total length, below the 5% gate
// that FindMaxDiffMidpoint applies. The single diverging segment is real (not fake), so the
// rejection is purely on the threshold.
UNIT_TEST(RouteBase_FindMaxDiffMidpoint_BelowThreshold)
{
  size_t constexpr kN = 30;
  vector<m2::PointD> path;
  path.reserve(kN + 1);
  path.push_back({0, 0});
  for (size_t i = 0; i < kN; ++i)
    path.push_back({static_cast<double>(i), 0});
  vector<Segment> originSegs;
  vector<Segment> altSegs;
  for (uint32_t i = 0; i < kN; ++i)
  {
    originSegs.emplace_back(0, 0, i, true);
    altSegs.emplace_back(0, i == kN / 2 ? 1 : 0, i, true);
  }
  auto const altRoute = MakeRoute(path, altSegs);
  auto const originRoute = MakeRoute(path, originSegs);

  TEST(!altRoute.FindMaxDiffMidpoint(originRoute.GetRouteSegments()).has_value(), ());
}

// 10 segments; segments [3..6] (4 of them) carry featureId 1 instead of 0. Diff fraction = 4/9 ≈
// 44%, well above the 5% gate. The single diff run is [3, 6], whose midpoint by distance lands at
// x = 4 (start dist = seg[2].dist = 2, end dist = seg[6].dist = 6, mid = 4).
UNIT_TEST(RouteBase_FindMaxDiffMidpoint_AboveThreshold)
{
  vector<m2::PointD> path = {{0, 0}, {0, 0}, {1, 0}, {2, 0}, {3, 0}, {4, 0}, {5, 0}, {6, 0}, {7, 0}, {8, 0}, {9, 0}};
  vector<Segment> originSegs;
  vector<Segment> altSegs;
  for (uint32_t i = 0; i < 10; ++i)
  {
    originSegs.emplace_back(0, 0, i, true);
    altSegs.emplace_back(0, (i >= 3 && i <= 6) ? 1 : 0, i, true);
  }
  auto const altRoute = MakeRoute(path, altSegs);
  auto const originRoute = MakeRoute(path, originSegs);

  auto const mid = altRoute.FindMaxDiffMidpoint(originRoute.GetRouteSegments());
  TEST(mid.has_value(), ());
  TEST_ALMOST_EQUAL_ABS(mid->x, 4.0, 1e-6, (*mid));
  TEST_ALMOST_EQUAL_ABS(mid->y, 0.0, 1e-6, (*mid));
}

// A route of kTestGeometry with |segments|, times {5, 10, 20, 40, 80} and every segment in |group|.
Route MakeTrafficRoute(vector<Segment> const & segments, traffic::SpeedGroup group)
{
  auto route = MakeRoute(kTestGeometry, segments);
  FillSegmentInfo({5.0, 10.0, 20.0, 40.0, 80.0}, route.GetRouteSegments());
  for (auto & s : route.GetRouteSegments())
    s.SetTraffic(group);
  return route;
}

vector<double> GetTimes(RouteBase const & route)
{
  vector<double> times;
  for (auto const & s : route.GetRouteSegments())
    times.push_back(s.GetTimeFromBeginningSec());
  return times;
}

RouteBase::TrafficGetter GetterOf(traffic::SpeedGroup group)
{
  return [group](Segment const &) { return group; };
}

UNIT_TEST(RouteBase_UpdateTraffic)
{
  using traffic::SpeedGroup;
  double constexpr kEps = 1e-9;
  // 12.5 of the group and 1.8 of the car estimator.
  double constexpr kG0 = 22.5;
  auto route = MakeTrafficRoute(kTestSegments, SpeedGroup::G5);
  auto const before = GetTimes(route);

  TEST(!route.UpdateTraffic(0, GetterOf(SpeedGroup::G5)), ("No colour changed."));
  TEST_EQUAL(GetTimes(route), before, ());

  // The const form says what the update is going to do.
  auto const estimate = route.EstimateTraffic(2, GetterOf(SpeedGroup::G0));
  TEST_ALMOST_EQUAL_ABS(estimate.m_timeSec, kG0 * 70.0, kEps, ());
  TEST_ALMOST_EQUAL_ABS(estimate.m_firstSegmentSec, kG0 * 10.0, kEps, ());
  TEST(!estimate.m_closed, ());
  TEST_EQUAL(GetTimes(route), before, ());

  TEST(route.UpdateTraffic(2, GetterOf(SpeedGroup::G0)), ());
  auto const jammed = GetTimes(route);
  for (size_t i = 0; i < jammed.size(); ++i)
  {
    TEST_EQUAL(route.GetTraffic(i), i < 2 ? SpeedGroup::G5 : SpeedGroup::G0, (i));
    if (i < 2)
      TEST_EQUAL(jammed[i], before[i], (i));
    else
      TEST_ALMOST_EQUAL_ABS(jammed[i], 10.0 + kG0 * (before[i] - 10.0), kEps, (i));
    if (i > 0)
      TEST_LESS(jammed[i - 1], jammed[i], (i));
  }
  TEST_ALMOST_EQUAL_ABS(route.GetTotalTimeSec() - jammed[1], estimate.m_timeSec, kEps, ());

  // Reversible: the same update again changes nothing, the old traffic gives the old times.
  TEST(!route.UpdateTraffic(2, GetterOf(SpeedGroup::G0)), ());
  TEST_EQUAL(GetTimes(route), jammed, ());
  TEST(route.UpdateTraffic(2, GetterOf(SpeedGroup::G5)), ());
  auto const restored = GetTimes(route);
  for (size_t i = 0; i < restored.size(); ++i)
    TEST_ALMOST_EQUAL_ABS(restored[i], before[i], kEps, (i));

  // A closed segment takes the time of a standing one.
  TEST(route.UpdateTraffic(4, GetterOf(SpeedGroup::TempBlock)), ());
  TEST_EQUAL(route.GetTraffic(4), SpeedGroup::TempBlock, ());
  TEST_ALMOST_EQUAL_ABS(route.GetTotalTimeSec(), 40.0 + kG0 * 40.0, kEps, ());
  TEST(route.UpdateTraffic(4, GetterOf(SpeedGroup::G0)), ());
  TEST_ALMOST_EQUAL_ABS(route.GetTotalTimeSec(), 40.0 + kG0 * 40.0, kEps, ());
}

UNIT_TEST(RouteBase_EstimateTrafficClosed)
{
  using traffic::SpeedGroup;
  auto const route = MakeTrafficRoute(kTestSegments, SpeedGroup::Unknown);
  auto const closedAt = [](uint32_t segmentIdx)
  {
    return [segmentIdx](Segment const & segment)
    { return segment.GetSegmentIdx() == segmentIdx ? SpeedGroup::TempBlock : SpeedGroup::Unknown; };
  };
  TEST(route.EstimateTraffic(0, closedAt(1)).m_closed, ());
  TEST(route.EstimateTraffic(1, closedAt(1)).m_closed, ());
  TEST(!route.EstimateTraffic(2, closedAt(1)).m_closed, ("Only the segments from the index on count."));
  TEST(route.EstimateTraffic(2, closedAt(4)).m_closed, ());
  TEST_ALMOST_EQUAL_ABS(route.EstimateTraffic(2, closedAt(4)).m_timeSec, 30.0 + 22.5 * 40.0, 1e-9, ());
}

// The ends of a leg which are not a part of a road have no traffic.
UNIT_TEST(RouteBase_UpdateTrafficSkipsFakeSegments)
{
  using traffic::SpeedGroup;
  auto route = MakeTrafficRoute(GetSegments()[1] /* fake head and tail */, SpeedGroup::Unknown);
  auto const before = GetTimes(route);
  auto const getter = [](Segment const & segment)
  {
    TEST(segment.IsRealSegment(), (segment));
    return SpeedGroup::G0;
  };
  TEST_ALMOST_EQUAL_ABS(route.EstimateTraffic(0, getter).m_timeSec, 5.0 + 22.5 * 35.0 + 40.0, 1e-9, ());
  TEST(route.UpdateTraffic(0, getter), ());
  TEST_EQUAL(route.GetTraffic(0), SpeedGroup::Unknown, ());
  TEST_EQUAL(route.GetTraffic(4), SpeedGroup::Unknown, ());
  TEST_EQUAL(route.GetTraffic(2), SpeedGroup::G0, ());
  TEST_EQUAL(GetTimes(route)[0], before[0], ());
  TEST_ALMOST_EQUAL_ABS(route.GetTotalTimeSec(), 5.0 + 22.5 * 35.0 + 40.0, 1e-9, ());
}

UNIT_TEST(Route_EstimateTrafficAhead)
{
  using traffic::SpeedGroup;
  double constexpr kEps = 1e-6;
  // The promotion makes the polyline to follow.
  Route route(static_cast<RouteBase const &>(MakeTrafficRoute(kTestSegments, SpeedGroup::G5)));
  // In the middle of the segment of 20 s to 40 s.
  TEST(route.MoveIterator(GetGps(1.0, 2.5)), ());
  TEST_EQUAL(route.GetCurrentIter().m_ind, 3, ());
  double const leftSec = route.GetCurrentTimeToEndSec();
  TEST_ALMOST_EQUAL_ABS(leftSec, 50.0, 0.1, ());

  // The same traffic: the time the route shows.
  auto const same = route.EstimateTrafficAhead(GetterOf(SpeedGroup::G5));
  TEST_ALMOST_EQUAL_ABS(same.m_timeSec, leftSec, kEps, ());
  TEST(!same.m_closed, ());

  auto const jammed = route.EstimateTrafficAhead(GetterOf(SpeedGroup::G0));
  TEST_ALMOST_EQUAL_ABS(jammed.m_timeSec, 22.5 * leftSec, kEps, ());
  TEST(route.EstimateTrafficAhead(GetterOf(SpeedGroup::TempBlock)).m_closed, ());

  // And the time it shows after the update.
  TEST(route.UpdateTraffic(route.GetCurrentIter().m_ind, GetterOf(SpeedGroup::G0)), ());
  TEST_ALMOST_EQUAL_ABS(route.GetCurrentTimeToEndSec(), jammed.m_timeSec, kEps, ());
}
}  // namespace route_tests
