#pragma once

#include "traffic/speed_groups.hpp"

#include "indexer/feature_data.hpp"

#include <cstdint>
#include <string>
#include <string_view>

namespace traffic
{
inline constexpr std::string_view kReportBaseUrlSettingsKey = "TrafficReportBaseUrl";

// Reports go only over HTTPS; |allowCleartext| (debug builds, for a test server) also accepts http://.
bool IsAcceptableReportUrl(std::string_view url, bool allowCleartext);

// Returns the runtime override of the report URL if it is set, TRAFFIC_REPORT_BASE_URL otherwise, and an empty
// string if that URL is not acceptable (see IsAcceptableReportUrl: http:// only in a debug build).
// An empty result means that nothing is observed and nothing is sent.
std::string GetReportBaseUrl();
// Sets the runtime override of the report URL. An empty |url| removes the override.
void SetReportBaseUrl(std::string const & url);

// A debug command about crowd reports, typed in the search bar.
struct ReportDebugCommand
{
  enum class Type
  {
    None,
    SharingOn,
    SharingOff,
    SetServer,
    ResetServer
  };

  Type m_type = Type::None;
  std::string_view m_url;  // SetServer only, as typed.
};

// A search query can also come from a link, from a web page or another app. The commands that turn sharing on and
// choose the server would bypass the consent dialog: they are recognised only when |isDebugBuild|. Turning sharing
// off and removing the server are commands in every build.
ReportDebugCommand ParseReportDebugCommand(std::string_view query, bool isDebugBuild);

// A phone's observation that a stretch of road is slower than normal, as sent to the server.
struct CrowdReport
{
  bool operator==(CrowdReport const &) const = default;

  std::string m_region;
  int64_t m_mapVersion = 0;
  uint32_t m_featureId = 0;
  uint16_t m_firstSegment = 0;
  uint16_t m_lastSegment = 0;
  uint8_t m_direction = 0;  // TrafficInfo::RoadSegmentId::kForwardDirection / kReverseDirection
  SpeedGroup m_group = SpeedGroup::G5;
  uint64_t m_time = 0;  // Seconds since the epoch, a multiple of kReportTimeStepSec.
};

// Reports carry coarse time so that they do not identify the moment of a trip.
uint64_t constexpr kReportTimeStepSec = 300;

uint64_t RoundReportTime(uint64_t secondsSinceEpoch);

std::string ToJson(CrowdReport const & report);

// |shown| is what the traffic data says for the stretch; Unknown if it says nothing.
bool IsReportDue(SpeedGroup observed, SpeedGroup shown);

// The roads traffic is matched and reported for: trunk, primary, secondary, links included.
bool IsTrafficRoad(feature::TypesHolder const & types);

// The roads the app reports for in this version: motorway and trunk of IsTrafficRoad(), not links.
bool IsReportableRoad(feature::TypesHolder const & types);
}  // namespace traffic
