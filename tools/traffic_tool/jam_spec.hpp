#pragma once

#include "traffic/traffic_info.hpp"

#include "geometry/latlon.hpp"

#include <functional>
#include <optional>
#include <string>
#include <vector>

namespace traffic_tool
{
// A circle on the map and the traffic value for all road segments that touch it.
struct JamSpec
{
  ms::LatLon m_center;
  double m_radiusM = 0.0;
  traffic::TrafficValue m_value;
};

// Parses "<lat>,<lon>,<radius_m>,<group>[,crowd]" where <group> is one of
// G0 G1 G2 G3 G4 G5 TempBlock. Returns nothing if |s| is anything else.
std::optional<JamSpec> ParseJamSpec(std::string const & s);

// Returns a value for every key: the value of the last jam in |jams| that the key's
// segment is inside of, or an unknown speed group if there is none.
using IsInsideFn = std::function<bool(traffic::TrafficInfo::RoadSegmentId const &, JamSpec const &)>;
std::vector<traffic::TrafficValue> BuildValues(std::vector<traffic::TrafficInfo::RoadSegmentId> const & keys,
                                               IsInsideFn const & isInside, std::vector<JamSpec> const & jams);
}  // namespace traffic_tool
