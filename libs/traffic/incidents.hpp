#pragma once

#include "traffic/traffic_info.hpp"

#include "indexer/mwm_set.hpp"

#include "geometry/latlon.hpp"

#include <cstddef>
#include <cstdint>
#include <optional>
#include <string>
#include <vector>

namespace traffic
{
// The incidents of a region come in a file of their own, <map version>/<Region>.incidents, next to
// its traffic file. See docs/superpowers/specs/2026-11-29-traffic-project-2b-incidents.md ("The file").
enum class IncidentKind : uint8_t
{
  Crash = 0,
  Stall = 1,
  Roadwork = 2,
  Hazard = 3
};

// Per travel lane from the left in the direction of travel.
enum class LaneState : uint8_t
{
  Open = 0,
  PartlyBlocked = 1,
  Blocked = 2
};

struct Incident
{
  bool operator==(Incident const & o) const = default;

  IncidentKind m_kind = IncidentKind::Crash;
  ms::LatLon m_position;
  // The road segment it is on, in the direction it affects; none for an incident that is only a point.
  std::optional<TrafficInfo::RoadSegmentId> m_segment;
  // Only an incident with a segment closes the road.
  bool m_closesRoad = false;
  // When it was reported, in seconds since the epoch.
  uint64_t m_reported = 0;
  // A LaneState per travel lane from the left; empty if the lanes are not known.
  std::vector<uint8_t> m_lanes;
  // Texts of the feed, at most 64 bytes of UTF-8 each, without control characters; any of them may be empty.
  std::string m_detail, m_road, m_heading, m_crossStreet;
};

struct Incidents
{
  bool operator==(Incidents const & o) const = default;

  // When the file was made, in seconds since the epoch; zero if it is not dated.
  uint64_t m_timestamp = 0;
  std::vector<Incident> m_items;
};

// What the lanes of an incident say, as data; the wording is a string of strings.txt.
struct LaneSummary
{
  enum class Effect : uint8_t
  {
    // No lane known to be affected.
    None,
    // m_count lanes are blocked.
    Blocked,
    // m_count lanes are partly blocked and none blocked, or no lane is open (Side::All) though not all are blocked.
    Affected,
  };
  // Where the blocked lanes are, if they are next to each other at an edge of the road.
  enum class Side : uint8_t
  {
    None,
    Left,
    Right,
    All,
  };

  bool operator==(LaneSummary const & o) const = default;

  Effect m_effect = Effect::None;
  Side m_side = Side::None;
  uint8_t m_count = 0;
  // The number of travel lanes.
  uint8_t m_total = 0;
};

// |lanes| are LaneState per travel lane from the left, as in Incident::m_lanes.
LaneSummary SummarizeLanes(std::vector<uint8_t> const & lanes);
// The key in strings.txt of the wording of |summary|; empty for Effect::None.
std::string LaneSummaryKey(LaneSummary const & summary);
// |format| is the localized string of LaneSummaryKey(): %1 is the count, %2 the number of lanes.
std::string FormatLaneSummary(LaneSummary const & summary, std::string const & format);

inline uint8_t constexpr kLatestIncidentsVersion = 1;
inline size_t constexpr kMaxIncidents = 1000;
inline size_t constexpr kMaxIncidentLanes = 16;
inline size_t constexpr kMaxIncidentStringBytes = 64;
// The most a file can have once inflated, every varuint at its longest (10 bytes): the header (version,
// time, count), and per incident kind and flags, five varuints, the lanes and four strings.
inline size_t constexpr kMaxIncidentsRawSize =
    1 + 2 * 10 + kMaxIncidents * (2 + 5 * 10 + 1 + kMaxIncidentLanes + 4 * (1 + kMaxIncidentStringBytes));

// Throws Reader::Exception if |data| is not a complete incidents file of the latest version within the caps
// above. The data comes from the network, so nothing about it is assumed.
Incidents DeserializeIncidents(std::vector<uint8_t> const & data);

// The answer to a request of the incidents of a region.
struct IncidentsResponse
{
  TrafficInfo::Availability m_availability = TrafficInfo::Availability::Unknown;
  // True if the server sent the file, false if it answered that the file has not changed.
  bool m_isNewData = false;
  // The incidents of the file if m_isNewData.
  Incidents m_incidents;
  // The time of the server when it answered, in seconds since the epoch; zero if it did not say.
  uint64_t m_serverTime = 0;
};

// Requests the incidents of |mwmId| the way TrafficInfo::ReceiveTrafficData() requests its traffic: with
// |etag| (changed only if a file was read), the Date header as the time of the server, and a 404 as no
// incidents. Returns false if there is no usable answer: then only m_availability and m_serverTime are set.
// *NOTE* This function must not be called on the UI thread.
bool ReceiveIncidents(MwmSet::MwmId const & mwmId, int64_t currentDataVersion, std::string & etag,
                      IncidentsResponse & response);

std::string DebugPrint(IncidentKind kind);
std::string DebugPrint(Incident const & incident);
std::string DebugPrint(Incidents const & incidents);
std::string DebugPrint(LaneSummary const & summary);
}  // namespace traffic
