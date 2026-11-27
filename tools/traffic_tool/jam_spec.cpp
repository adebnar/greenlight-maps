#include "traffic_tool/jam_spec.hpp"

#include "traffic/speed_groups.hpp"

#include <cmath>
#include <cstdlib>
#include <string_view>

namespace traffic_tool
{
namespace
{
std::vector<std::string> Split(std::string const & s)
{
  std::vector<std::string> parts;
  size_t begin = 0;
  while (true)
  {
    size_t const end = s.find(',', begin);
    parts.push_back(s.substr(begin, end == std::string::npos ? end : end - begin));
    if (end == std::string::npos)
      return parts;
    begin = end + 1;
  }
}

// Accepts only a finite number that takes the whole string.
bool ToFiniteDouble(std::string const & s, double & result)
{
  if (s.empty() || std::isspace(static_cast<unsigned char>(s.front())))
    return false;
  char * end = nullptr;
  result = std::strtod(s.c_str(), &end);
  return end == s.c_str() + s.size() && std::isfinite(result);
}

bool ToSpeedGroup(std::string_view s, traffic::SpeedGroup & group)
{
  using traffic::SpeedGroup;
  for (auto const g : {SpeedGroup::G0, SpeedGroup::G1, SpeedGroup::G2, SpeedGroup::G3, SpeedGroup::G4, SpeedGroup::G5,
                       SpeedGroup::TempBlock})
  {
    if (DebugPrint(g) == s)
    {
      group = g;
      return true;
    }
  }
  return false;
}
}  // namespace

std::optional<JamSpec> ParseJamSpec(std::string const & s)
{
  auto const parts = Split(s);
  if (parts.size() != 4 && parts.size() != 5)
    return {};

  JamSpec jam;
  if (!ToFiniteDouble(parts[0], jam.m_center.m_lat) || !ToFiniteDouble(parts[1], jam.m_center.m_lon) ||
      !ToFiniteDouble(parts[2], jam.m_radiusM) || !ToSpeedGroup(parts[3], jam.m_value.m_group))
  {
    return {};
  }

  if (std::abs(jam.m_center.m_lat) > 90.0 || std::abs(jam.m_center.m_lon) > 180.0 || jam.m_radiusM <= 0.0)
    return {};

  if (parts.size() == 5)
  {
    if (parts[4] != "crowd")
      return {};
    jam.m_value.m_provenance = traffic::Provenance::Crowd;
  }
  return jam;
}

std::vector<traffic::TrafficValue> BuildValues(std::vector<traffic::TrafficInfo::RoadSegmentId> const & keys,
                                               IsInsideFn const & isInside, std::vector<JamSpec> const & jams)
{
  std::vector<traffic::TrafficValue> values(keys.size());
  for (size_t i = 0; i < keys.size(); ++i)
    for (auto const & jam : jams)
      if (isInside(keys[i], jam))
        values[i] = jam.m_value;
  return values;
}
}  // namespace traffic_tool
