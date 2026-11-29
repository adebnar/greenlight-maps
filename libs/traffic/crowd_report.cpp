#include "traffic/crowd_report.hpp"

#include "indexer/ftypes_matcher.hpp"

#include "platform/settings.hpp"

#include "base/base.hpp"

#include <cstdio>
#include <locale>
#include <sstream>

#include "private.h"

namespace traffic
{
bool IsAcceptableReportUrl(std::string_view url, bool allowCleartext)
{
  auto const hasScheme = [url](std::string_view scheme)
  { return url.starts_with(scheme) && url.size() > scheme.size(); };
  return hasScheme("https://") || (allowCleartext && hasScheme("http://"));
}

std::string GetReportBaseUrl()
{
  std::string url;
  if (!settings::Get(kReportBaseUrlSettingsKey, url) || url.empty())
    url = TRAFFIC_REPORT_BASE_URL;
  // Plain HTTP only to reach a test server, such as the computer from the Android emulator.
  if (!IsAcceptableReportUrl(url, IF_DEBUG_ELSE(true, false)))
    return {};
  return url;
}

void SetReportBaseUrl(std::string const & url)
{
  if (url.empty())
    settings::Delete(kReportBaseUrlSettingsKey);
  else
    settings::Set(kReportBaseUrlSettingsKey, url);
}

ReportDebugCommand ParseReportDebugCommand(std::string_view query, bool isDebugBuild)
{
  using Type = ReportDebugCommand::Type;
  std::string_view constexpr kSetServer = "?traffic-report-server:";
  if (query == "?no-traffic-sharing")
    return {Type::SharingOff};
  if (query == "?no-traffic-report-server")
    return {Type::ResetServer};
  if (!isDebugBuild)
    return {};
  if (query == "?traffic-sharing")
    return {Type::SharingOn};
  if (query.starts_with(kSetServer))
    return {Type::SetServer, query.substr(kSetServer.size())};
  return {};
}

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
