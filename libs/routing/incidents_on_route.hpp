#pragma once

#include "routing/route.hpp"
#include "routing/segment.hpp"

#include "routing_common/num_mwm_id.hpp"

#include "traffic/incidents.hpp"

#include "geometry/point2d.hpp"

#include <cstdint>
#include <map>
#include <optional>
#include <string>
#include <vector>

namespace routing
{
// A traffic incident that lies on a road segment, in the direction of the segment.
struct IncidentOnSegment
{
  bool operator==(IncidentOnSegment const & o) const = default;

  traffic::IncidentKind m_kind = traffic::IncidentKind::Crash;
  // In mercator.
  m2::PointD m_point;
  std::vector<uint8_t> m_lanes;
  bool m_closesRoad = false;
};

// Several incidents may lie on one segment.
using IncidentsBySegment = std::multimap<Segment, IncidentOnSegment>;

// Replaces the incidents of |mwmId| in |table| by those of |incidents| that have a segment.
void SetIncidentsOfMwm(NumMwmId mwmId, std::vector<traffic::Incident> const & incidents, IncidentsBySegment & table);

struct IncidentAhead
{
  bool operator==(IncidentAhead const & o) const = default;

  traffic::IncidentKind m_kind = traffic::IncidentKind::Crash;
  // Along the route from the current position; zero while the incident is being passed.
  double m_distanceM = 0.0;
  std::vector<uint8_t> m_lanes;
  bool m_closesRoad = false;
};

inline double constexpr kIncidentLookAheadM = 5000.0;
// An incident stays "ahead" until the position is this far past it, so that a position matched a little
// ahead of the car does not drop it early.
inline double constexpr kIncidentPassedMarginM = 15.0;

// The nearest incident within |lookAheadM| ahead of |passedM| (the distance from the beginning of the route)
// on a segment of the route, in the direction the route takes it. A route segment ends at its junction and
// starts at the junction of the segment before it, the first one at |routeStart|; the incident is put at its point
// projected on that line.
std::optional<IncidentAhead> FindIncidentAhead(std::vector<RouteSegment> const & segments,
                                               m2::PointD const & routeStart, double passedM,
                                               IncidentsBySegment const & incidents,
                                               double lookAheadM = kIncidentLookAheadM);

std::string DebugPrint(IncidentAhead const & incident);
}  // namespace routing
