#include "traffic/incidents.hpp"

#include "platform/localization.hpp"

#include "coding/reader.hpp"

#include "base/assert.hpp"
#include "base/logging.hpp"
#include "base/string_utils.hpp"

#include <algorithm>
#include <cstdint>
#include <sstream>
#include <utility>

#include <utf8.h>

#include "defines.hpp"

namespace traffic
{
namespace incidents_format
{
uint8_t constexpr kHasSegment = 0x01;
uint8_t constexpr kReverse = 0x02;
uint8_t constexpr kClosesRoad = 0x04;
uint8_t constexpr kKnownFlags = kHasSegment | kReverse | kClosesRoad;
uint64_t constexpr kScale = 100000;
uint64_t constexpr kMaxSegmentIndex = uint64_t{1} << 15;

using Source = ReaderSource<MemReaderWithExceptions>;

uint8_t ReadByte(Source & src)
{
  return ReadPrimitiveFromSource<uint8_t>(src);
}

// A varuint of at most 10 bytes whose value fits 64 bits.
uint64_t ReadVarUint(Source & src)
{
  uint64_t result = 0;
  for (uint8_t shift = 0; shift < 64; shift += 7)
  {
    auto const byte = ReadByte(src);
    // The 10th byte holds the 64th bit only.
    if (shift == 63 && byte > 1)
      MYTHROW(Reader::Exception, ("A number in incidents does not fit 64 bits."));
    result |= static_cast<uint64_t>(byte & 0x7F) << shift;
    if ((byte & 0x80) == 0)
      return result;
  }
  UNREACHABLE();
}

// A code point that is not shown: a control or a format character such as a direction override.
bool IsHidden(char32_t c)
{
  return c < 0x20 || (c >= 0x7F && c < 0xA0) || c == 0xAD || c == 0x061C || (c >= 0x200B && c <= 0x200F) ||
         (c >= 0x202A && c <= 0x202E) || (c >= 0x2060 && c <= 0x206F) || c == 0xFEFF;
}

std::string ReadString(Source & src)
{
  auto const size = ReadByte(src);
  if (size > kMaxIncidentStringBytes)
    MYTHROW(Reader::Exception, ("A string of", size, "bytes in incidents."));
  std::string raw(size, '\0');
  src.Read(raw.data(), size);
  if (!utf8::is_valid(raw.begin(), raw.end()))
    MYTHROW(Reader::Exception, ("A string in incidents is not UTF-8."));

  // The server cleans the texts of the feed as well; a line break between two words leaves a space.
  std::string result;
  for (auto it = raw.begin(); it != raw.end();)
  {
    auto const begin = it;
    auto const c = utf8::unchecked::next(it);
    if (c == '\t' || c == '\n' || c == '\v' || c == '\f' || c == '\r' || c == 0x2028 || c == 0x2029)
      result.push_back(' ');
    else if (!IsHidden(c))
      result.append(begin, it);
  }
  strings::Trim(result);
  return result;
}

Incident ReadIncident(Source & src)
{
  Incident incident;
  auto const kind = ReadByte(src);
  if (kind > static_cast<uint8_t>(IncidentKind::Hazard))
    MYTHROW(Reader::Exception, ("Unknown incident kind", kind));
  incident.m_kind = static_cast<IncidentKind>(kind);

  auto const flags = ReadByte(src);
  if ((flags & ~kKnownFlags) != 0)
    MYTHROW(Reader::Exception, ("Unknown incident flags", flags));
  if ((flags & (kReverse | kClosesRoad)) != 0 && (flags & kHasSegment) == 0)
    MYTHROW(Reader::Exception, ("An incident closes a road or has a direction without a segment."));

  auto const lat = ReadVarUint(src);
  auto const lon = ReadVarUint(src);
  if (lat > 180 * kScale || lon > 360 * kScale)
    MYTHROW(Reader::Exception, ("Incident coordinates out of range", lat, lon));
  incident.m_position = ms::LatLon(static_cast<double>(lat) / kScale - 90.0, static_cast<double>(lon) / kScale - 180.0);

  if ((flags & kHasSegment) != 0)
  {
    auto const fid = ReadVarUint(src);
    auto const idx = ReadVarUint(src);
    if (fid > UINT32_MAX || idx >= kMaxSegmentIndex)
      MYTHROW(Reader::Exception, ("Incident segment out of range", fid, idx));
    uint8_t const dir = (flags & kReverse) != 0 ? TrafficInfo::RoadSegmentId::kReverseDirection
                                                : TrafficInfo::RoadSegmentId::kForwardDirection;
    incident.m_segment = TrafficInfo::RoadSegmentId(static_cast<uint32_t>(fid), static_cast<uint16_t>(idx), dir);
    incident.m_closesRoad = (flags & kClosesRoad) != 0;
  }

  incident.m_reported = ReadVarUint(src);

  auto const numLanes = ReadByte(src);
  if (numLanes > kMaxIncidentLanes)
    MYTHROW(Reader::Exception, (numLanes, "lanes of an incident."));
  incident.m_lanes.resize(numLanes);
  // data() of an empty vector may be null.
  if (numLanes)
    src.Read(incident.m_lanes.data(), numLanes);
  for (auto const lane : incident.m_lanes)
    if (lane > static_cast<uint8_t>(LaneState::Blocked))
      MYTHROW(Reader::Exception, ("Unknown lane state", lane));

  incident.m_detail = ReadString(src);
  incident.m_road = ReadString(src);
  incident.m_heading = ReadString(src);
  incident.m_crossStreet = ReadString(src);
  return incident;
}
}  // namespace incidents_format

Incidents DeserializeIncidents(std::vector<uint8_t> const & data)
{
  using namespace incidents_format;

  auto const raw = InflateRegionFile(data, kMaxIncidentsRawSize);
  MemReaderWithExceptions reader(raw.data(), raw.size());
  Source src(reader);

  auto const version = ReadByte(src);
  if (version != kLatestIncidentsVersion)
    MYTHROW(Reader::Exception, ("Unsupported version of incidents:", version));

  Incidents result;
  result.m_timestamp = ReadVarUint(src);
  auto const count = ReadVarUint(src);
  if (count > kMaxIncidents)
    MYTHROW(Reader::Exception, (count, "incidents."));

  result.m_items.reserve(count);
  for (uint64_t i = 0; i < count; ++i)
    result.m_items.push_back(ReadIncident(src));

  if (src.Size() != 0)
    MYTHROW(Reader::Exception, ("Unexpected", src.Size(), "bytes after incidents."));
  return result;
}

LaneSummary SummarizeLanes(std::vector<uint8_t> const & lanes)
{
  auto const isBlocked = [](uint8_t lane) { return lane == static_cast<uint8_t>(LaneState::Blocked); };
  auto const isPartly = [](uint8_t lane) { return lane == static_cast<uint8_t>(LaneState::PartlyBlocked); };
  auto const blocked = static_cast<size_t>(std::count_if(lanes.begin(), lanes.end(), isBlocked));
  auto const partly = static_cast<size_t>(std::count_if(lanes.begin(), lanes.end(), isPartly));

  LaneSummary summary;
  if (blocked == 0 && partly == 0)
    return summary;

  ASSERT_LESS_OR_EQUAL(lanes.size(), kMaxIncidentLanes, ());
  summary.m_total = static_cast<uint8_t>(lanes.size());
  // No lane open: naming only the blocked ones would understate it.
  if (blocked + partly == lanes.size() && blocked != lanes.size())
  {
    summary.m_effect = LaneSummary::Effect::Affected;
    summary.m_side = LaneSummary::Side::All;
    summary.m_count = summary.m_total;
    return summary;
  }
  if (blocked == 0)
  {
    summary.m_effect = LaneSummary::Effect::Affected;
    summary.m_count = static_cast<uint8_t>(partly);
    return summary;
  }

  summary.m_effect = LaneSummary::Effect::Blocked;
  summary.m_count = static_cast<uint8_t>(blocked);
  if (blocked == lanes.size())
    summary.m_side = LaneSummary::Side::All;
  else if (std::all_of(lanes.begin(), lanes.begin() + blocked, isBlocked))
    summary.m_side = LaneSummary::Side::Left;
  else if (std::all_of(lanes.end() - blocked, lanes.end(), isBlocked))
    summary.m_side = LaneSummary::Side::Right;
  return summary;
}

std::string LaneSummaryKey(LaneSummary const & summary)
{
  using Effect = LaneSummary::Effect;
  using Side = LaneSummary::Side;
  switch (summary.m_effect)
  {
  case Effect::None: return {};
  case Effect::Affected:
    return summary.m_side == Side::All ? "traffic_incident_lanes_all_affected" : "traffic_incident_lanes_affected";
  case Effect::Blocked:
    switch (summary.m_side)
    {
    case Side::All: return "traffic_incident_lanes_all_blocked";
    case Side::Left:
      return summary.m_count == 1 ? "traffic_incident_lane_left_blocked" : "traffic_incident_lanes_left_blocked";
    case Side::Right:
      return summary.m_count == 1 ? "traffic_incident_lane_right_blocked" : "traffic_incident_lanes_right_blocked";
    case Side::None: return "traffic_incident_lanes_blocked";
    }
  }
  UNREACHABLE();
}

std::string FormatLaneSummary(LaneSummary const & summary, std::string const & format)
{
  if (summary.m_effect == LaneSummary::Effect::None)
    return {};
  return platform::FormatPlaceholders(format, {std::to_string(summary.m_count), std::to_string(summary.m_total)});
}

bool ReceiveIncidents(MwmSet::MwmId const & mwmId, int64_t currentDataVersion, std::string & etag,
                      IncidentsResponse & response)
{
  response = {};
  // Without a data source there is nothing to request and nothing to report as an error.
  if (GetBaseUrl().empty())
  {
    response.m_availability = TrafficInfo::Availability::NoData;
    return false;
  }

  auto file = RequestRegionFile(mwmId, TRAFFIC_INCIDENTS_FILE_EXTENSION, etag, currentDataVersion);
  response.m_serverTime = file.m_serverTime;
  response.m_availability = file.m_availability;
  switch (file.m_status)
  {
  case RegionFileStatus::New: break;
  case RegionFileStatus::NotChanged: return true;
  case RegionFileStatus::NotFound:
  case RegionFileStatus::Error: return false;
  }

  try
  {
    response.m_incidents = DeserializeIncidents(std::vector<uint8_t>(file.m_contents.cbegin(), file.m_contents.cend()));
  }
  catch (Reader::Exception const & e)
  {
    response.m_availability = TrafficInfo::Availability::NoData;
    LOG(LWARNING, ("Could not read the incidents of", mwmId, e.Msg()));
    return false;
  }
  response.m_isNewData = true;
  // The tag of an earlier answer does not describe this one.
  etag = std::move(file.m_etag);
  return true;
}

std::string DebugPrint(IncidentKind kind)
{
  switch (kind)
  {
  case IncidentKind::Crash: return "Crash";
  case IncidentKind::Stall: return "Stall";
  case IncidentKind::Roadwork: return "Roadwork";
  case IncidentKind::Hazard: return "Hazard";
  }
  UNREACHABLE();
}

std::string DebugPrint(Incident const & incident)
{
  std::ostringstream out;
  out << "Incident [ " << DebugPrint(incident.m_kind) << ", " << DebugPrint(incident.m_position);
  if (incident.m_segment)
    out << ", " << DebugPrint(*incident.m_segment);
  if (incident.m_closesRoad)
    out << ", closes the road";
  out << ", reported " << incident.m_reported << ", lanes [";
  for (auto const lane : incident.m_lanes)
    out << ' ' << static_cast<int>(lane);
  out << " ], \"" << incident.m_detail << "\", \"" << incident.m_road << "\", \"" << incident.m_heading << "\", \""
      << incident.m_crossStreet << "\" ]";
  return out.str();
}

std::string DebugPrint(Incidents const & incidents)
{
  std::ostringstream out;
  out << "Incidents [ made at " << incidents.m_timestamp << ", " << ::DebugPrint(incidents.m_items) << " ]";
  return out.str();
}

std::string DebugPrint(LaneSummary const & summary)
{
  std::ostringstream out;
  out << "LaneSummary [ effect " << static_cast<int>(summary.m_effect) << ", side " << static_cast<int>(summary.m_side)
      << ", " << static_cast<int>(summary.m_count) << " of " << static_cast<int>(summary.m_total) << " ]";
  return out.str();
}
}  // namespace traffic
