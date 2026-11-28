#pragma once

#include "traffic/crowd_report_sender.hpp"
#include "traffic/stretch_tracker.hpp"

#include <functional>
#include <optional>
#include <string>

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
  };

  using GetBaseUrlFn = std::function<std::string()>;

  explicit CrowdReporter(traffic::CrowdReportSender sender = {}, GetBaseUrlFn getBaseUrl = traffic::GetReportBaseUrl);

  // Whether a position in |context| is wanted. When it is not, nothing about the position is to be read.
  bool IsObserving(Context const & context) const;

  // Metres driven along the routes since the first observed position, from |distOnRouteM|, the distance from the
  // beginning of the current route. The routes before the last OnRouteChanged() count with what was driven on them.
  double GetDistFromOrigin(double distOnRouteM);

  // Called on the GUI thread for every matched location.
  void OnLocation(Context const & context, traffic::RoutePosition const & position);
  // Navigation ended or the route is being rebuilt.
  void OnRouteChanged();
  void OnNavigationEnded();
  void SetEnabled(bool enabled);  // sharing on and traffic on
  bool IsEnabled() const { return m_enabled; }

private:
  traffic::CrowdReportSender m_sender;
  GetBaseUrlFn m_getBaseUrl;
  traffic::StretchTracker m_tracker;
  bool m_enabled = false;

  // The distance driven since the origin: on the previous routes, and where the current one was first observed.
  double m_previousRoutesM = 0.0;
  std::optional<double> m_routeStartM;
  double m_routeLastM = 0.0;
};
