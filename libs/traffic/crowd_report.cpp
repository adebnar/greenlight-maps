#include "traffic/crowd_report.hpp"

#include "indexer/ftypes_matcher.hpp"

#include <cstdio>
#include <locale>
#include <sstream>

namespace traffic
{
uint64_t RoundReportTime(uint64_t secondsSinceEpoch)
{
  return secondsSinceEpoch / kReportTimeStepSec * kReportTimeStepSec;
}

std::string ToJson(CrowdReport const & report)
{
  std::ostringstream out;
  // The global locale may group digits.
  out.imbue(std::locale::classic());
  out << "{\"r\":\"";
  for (char const c : report.m_region)
  {
    auto const byte = static_cast<unsigned char>(c);
    if (byte < 0x20 || byte == 0x7F)
    {
      char escaped[7];
      std::snprintf(escaped, sizeof(escaped), "\\u%04x", byte);
      out << escaped;
      continue;
    }
    if (c == '"' || c == '\\')
      out << '\\';
    out << c;
  }
  out << "\",\"v\":" << report.m_mapVersion << ",\"f\":" << report.m_featureId << ",\"a\":" << report.m_firstSegment
      << ",\"b\":" << report.m_lastSegment << ",\"d\":" << static_cast<unsigned>(report.m_direction)
      << ",\"g\":" << static_cast<unsigned>(report.m_group) << ",\"t\":" << report.m_time << '}';
  return out.str();
}

bool IsReportDue(SpeedGroup observed, SpeedGroup shown)
{
  if (observed > SpeedGroup::G5 || shown == SpeedGroup::TempBlock)
    return false;

  // The map shows a slowdown: any observation confirms or clears it.
  if (shown <= SpeedGroup::G3)
    return true;

  // The map shows a heavy slowdown or nothing: report only if it is at least two groups worse.
  auto const shownGroup = shown == SpeedGroup::Unknown ? SpeedGroup::G5 : shown;
  return static_cast<int>(observed) <= static_cast<int>(shownGroup) - 2;
}

bool IsReportableRoad(feature::TypesHolder const & types)
{
  return IsTrafficRoad(types) && ftypes::GetHighwayClass(types) == ftypes::HighwayClass::Trunk &&
         !ftypes::IsLinkChecker::Instance()(types);
}
}  // namespace traffic
