#pragma once

#include "traffic/crowd_report_sender.hpp"
#include "traffic/stretch_tracker.hpp"
#include "traffic/traffic_server_url.hpp"

#include <cstddef>
#include <ctime>
#include <functional>
#include <optional>
#include <string>
#include <vector>

namespace routing
{
class RouteSegment;
}

// The speed limit of |segments[idx]| at |time| in km/h, 0 if there is none. A segment without a limit takes the one of
// the nearest following segment of the same road (map, feature and direction): the partial first segment of a route
// carries none, although its road has one.
double GetCrowdSegmentLimitKmPH(std::vector<routing::RouteSegment> const & segments, size_t idx, time_t time);

// The distance from |distFromBeginM| on the route to the end of the leg the car is on, the leg that ends with the
// segment before |endSegmentIdx|: the next intermediate point, or the finish. 0 if the car is past it.
double GetCrowdDistToLegEndM(std::vector<routing::RouteSegment> const & segments, size_t endSegmentIdx,
                             double distFromBeginM);

// Turns the positions of a car navigation into crowd reports, only with the user's consent and only while all the
// gates hold. Whenever a gate is in doubt nothing is observed and nothing is sent. GUI thread only.
class CrowdReporter
{
public:
  // What the reporter needs to know about a route position; RoutingManager fills it.
  struct Context
  {
    bool m_isVehicle = false;
    bool m_isOnRouteAndFollowing = false;
    bool m_isTrack = false;
    // Following, and the session is rebuilding the route while the car is on it (traffic changed): a moment without
    // positions that does not end the stretch in progress. A car that left the route is OnLeftRoute().
    bool m_isRebuilding = false;
  };

  using GetBaseUrlFn = std::function<std::string()>;

  explicit CrowdReporter(traffic::CrowdReportSender sender = {}, GetBaseUrlFn getBaseUrl = traffic::GetReportBaseUrl);

  // Whether a position in |context| is wanted. When it is not, nothing about the position is to be read.
  bool IsObserving(Context const & context) const;

  // Metres driven along the routes since the first observed position, from |distOnRouteM|, the distance from the
  // beginning of the current route. The routes before the last OnNewRoute() count with what was driven on them.
  double GetDistFromOrigin(double distOnRouteM);
  // Metres driven since the origin or the last passed intermediate point, whichever is nearer, from
  // |distFromOriginM|, the last result of GetDistFromOrigin().
  double GetDistFromStart(double distFromOriginM) const;

  // Called on the GUI thread for every matched location. When a gate fails the stretch in progress is dropped, unless
  // the only one that fails is that the route is being rebuilt: then the stretch is paused.
  void OnLocation(Context const & context, traffic::RoutePosition const & position);
  // The route is being rebuilt while following: the stretch in progress is paused. The old route stays in use, and
  // the distances are measured on it, until OnNewRoute(), or for good if the rebuild brings no route.
  void OnRouteChanged();
  // A rebuilt route replaced the one the distances were measured on: what was driven on the old one is kept, the
  // next distance is the start of the new one, and the stretch in progress is paused across the swap.
  void OnNewRoute();
  // The car left the route: the stretch in progress is dropped (its last positions did not move on the route), the
  // origin and the unsent reports stay.
  void OnLeftRoute();
  // The car passed an intermediate point of the route: it counts as the origin, from the next position on.
  void OnCheckpointPassed();
  // Navigation ended: the stretch in progress, the unsent reports and the origin are dropped.
  void OnNavigationEnded();
  void SetEnabled(bool enabled);  // sharing on and traffic on
  bool IsEnabled() const { return m_enabled; }

private:
  bool IsPausing(Context const & context) const;

  traffic::CrowdReportSender m_sender;
  GetBaseUrlFn m_getBaseUrl;
  traffic::StretchTracker m_tracker;
  bool m_enabled = false;

  // The distance driven since the origin: on the previous routes, and where the current one was first observed.
  double m_previousRoutesM = 0.0;
  std::optional<double> m_routeStartM;
  double m_routeLastM = 0.0;
  // The distance from the origin of the last passed intermediate point, 0 for none: the origin is the start.
  double m_lastCheckpointM = 0.0;
  // An intermediate point was passed and the next GetDistFromOrigin() is where.
  bool m_isCheckpointPassed = false;
};
