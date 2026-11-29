#pragma once

#include "traffic/speed_groups.hpp"

#include "indexer/mwm_set.hpp"

#include "coding/reader.hpp"

#include <cstdint>
#include <functional>
#include <map>
#include <set>
#include <string>
#include <string_view>
#include <utility>
#include <vector>

namespace traffic
{
inline constexpr std::string_view kBaseUrlSettingsKey = "TrafficBaseUrl";

// Whether a debug build takes |url| as the traffic server: https://, or http:// to this computer or to the computer
// that runs the Android emulator (10.0.2.2), for a test server.
bool IsAcceptableTrafficServerUrl(std::string_view url);

// The traffic data URL for the runtime override |overrideUrl| (empty if none). A release build always uses
// TRAFFIC_DATA_BASE_URL: an override saved by a debug or an older build is ignored there. A debug build uses
// |overrideUrl| if IsAcceptableTrafficServerUrl().
std::string ChooseBaseUrl(std::string const & overrideUrl, bool isDebugBuild);

// ChooseBaseUrl() of the stored override for this build. An empty result means that there is no traffic data source.
std::string GetBaseUrl();
// Sets the runtime override of the traffic data URL. An empty |url| removes the override.
void SetBaseUrl(std::string const & url);

// A debug command about traffic, typed in the search bar.
struct TrafficDebugCommand
{
  enum class Type
  {
    None,
    LayerOn,
    LayerOff,
    ShowServer,
    SetServer,
    ResetServer
  };

  Type m_type = Type::None;
  std::string_view m_url;  // SetServer only, as typed.
};

// A search query can also come from a link, from a web page or another app. The commands that turn the layer on and
// choose the server would let a link send the traffic requests anywhere: they are recognised only when
// |isDebugBuild|. Turning the layer off, removing the server and showing it are commands in every build.
TrafficDebugCommand ParseTrafficDebugCommand(std::string_view query, bool isDebugBuild);

// How a request of a file of a region ended, see RequestRegionFile().
enum class RegionFileStatus
{
  New,
  NotChanged,
  NotFound,
  Error,
};

// Where the information about a road segment comes from.
enum class Provenance : uint8_t
{
  // A road authority or another official feed.
  Official = 0,
  // Aggregated reports of the app users.
  Crowd = 1
};

struct TrafficValue
{
  bool operator==(TrafficValue const & o) const = default;

  SpeedGroup m_group = SpeedGroup::Unknown;
  Provenance m_provenance = Provenance::Official;
};

// This class is responsible for providing the real-time
// information about road traffic for one mwm file.
class TrafficInfo
{
public:
  static uint8_t const kLatestKeysVersion;
  static uint8_t const kLatestValuesVersion;
  // No map has more road segments than this; anything above it is not traffic keys.
  static size_t constexpr kMaxKeysCount = size_t{1} << 25;
  // Traffic values for more road segments than this are not accepted: every segment with
  // traffic takes memory in the coloring, and real traffic covers a small share of the roads.
  static size_t constexpr kMaxSegmentsCount = size_t{1} << 20;
  // Traffic made longer ago than this is not shown: the server has stopped making it.
  // A server renews the timestamp of traffic that does not change every few minutes.
  static uint64_t constexpr kMaxDataAgeSec = 15 * 60;

  enum class Availability
  {
    IsAvailable,
    NoData,
    ExpiredData,
    ExpiredApp,
    Unknown
  };

  struct RoadSegmentId
  {
    // m_dir can be kForwardDirection or kReverseDirection.
    static uint8_t constexpr kForwardDirection = 0;
    static uint8_t constexpr kReverseDirection = 1;

    RoadSegmentId();

    RoadSegmentId(uint32_t fid, uint16_t idx, uint8_t dir);

    bool operator==(RoadSegmentId const & o) const { return m_fid == o.m_fid && m_idx == o.m_idx && m_dir == o.m_dir; }

    bool operator<(RoadSegmentId const & o) const
    {
      if (m_fid != o.m_fid)
        return m_fid < o.m_fid;
      if (m_idx != o.m_idx)
        return m_idx < o.m_idx;
      return m_dir < o.m_dir;
    }

    uint32_t GetFid() const { return m_fid; }
    uint16_t GetIdx() const { return m_idx; }
    uint8_t GetDir() const { return m_dir; }

    // The ordinal number of feature this segment belongs to.
    uint32_t m_fid;

    // The ordinal number of this segment in the list of
    // its feature's segments.
    uint16_t m_idx : 15;

    // The direction of the segment.
    uint8_t m_dir : 1;
  };

  // todo(@m) unordered_map?
  using Coloring = std::map<RoadSegmentId, SpeedGroup>;

  // The traffic on one road segment, and the traffic of a map: the segments that are not listed have none.
  using SegmentValue = std::pair<RoadSegmentId, TrafficValue>;
  using SegmentValues = std::vector<SegmentValue>;

  TrafficInfo() = default;

  TrafficInfo(MwmSet::MwmId const & mwmId, int64_t currentDataVersion);

  // The URL of the file of region |name| with |extension|, such as TRAFFIC_FILE_EXTENSION.
  // Returns an empty string if |baseUrl| is empty.
  static std::string MakeRemoteURL(std::string const & baseUrl, std::string const & name, uint64_t version,
                                   std::string_view extension);

  // Interprets the body of a 404 response, which is expected to hold the map data version
  // the server has traffic for. Any other body means that there is no data.
  static Availability AvailabilityFor404(std::string const & body, int64_t mwmVersion, int64_t currentDataVersion);

  static TrafficInfo BuildForTesting(Coloring && coloring);

  // The memory that a Coloring of |numSegments| entries takes.
  static size_t ColoringMemorySize(size_t numSegments);

  // Returns true if traffic made at |timestamp| is too old at |now|, both in seconds since the epoch.
  // A zero timestamp means that the traffic is not dated, and it is never too old.
  static bool IsOutdated(uint64_t timestamp, uint64_t now);

  // The seconds since the epoch of the Date header of an HTTP answer ("Sat, 28 Nov 2026 16:04:44 GMT"),
  // zero if |date| is not one.
  static uint64_t ParseHttpDate(std::string_view date);

  // Fetches the latest traffic data from the server and updates the coloring and ETag.
  // Construct the url by passing an MwmId.
  // The ETag or entity tag is part of HTTP, the protocol for the World Wide Web.
  // It is one of several mechanisms that HTTP provides for web cache validation,
  // which allows a client to make conditional requests.
  // *NOTE* This method must not be called on the UI thread.
  bool ReceiveTrafficData(std::string & etag);

  // Returns the latest known speed group by a feature segment's id
  // or SpeedGroup::Unknown if there is no information about the segment.
  SpeedGroup GetSpeedGroup(RoadSegmentId const & id) const;

  // Returns true if the known speed group of the segment comes from the reports of the app users.
  bool IsCrowdSourced(RoadSegmentId const & id) const;

  MwmSet::MwmId const & GetMwmId() const { return m_mwmId; }
  Coloring const & GetColoring() const { return m_coloring; }
  Availability GetAvailability() const { return m_availability; }
  // Returns true if the last ReceiveTrafficData() brought the traffic from the server,
  // false if the server answered that it has not changed.
  bool IsNewData() const { return m_isNewData; }
  // When the traffic of the last ReceiveTrafficData() was made, in seconds since the epoch.
  // Zero if it is not dated or if IsNewData() is false.
  uint64_t GetTimestamp() const { return m_timestamp; }
  // The time of the server when it answered the last ReceiveTrafficData(), in seconds since the epoch.
  // Zero if the server did not say. The age of traffic is measured against it rather than against the
  // clock of the device, which may be wrong.
  uint64_t GetServerTime() const { return m_serverTime; }
  // The same for the same traffic, and different for different traffic as good as always.
  uint64_t GetContentHash() const;

  // Extracts RoadSegmentIds from mwm and stores them in a sorted order.
  static void ExtractTrafficKeys(std::string const & mwmPath, std::vector<RoadSegmentId> & result);

  // Adds the unknown values to the partially known coloring map |knownColors|
  // so that the keys of the resulting map are exactly |keys|.
  static void CombineColorings(std::vector<TrafficInfo::RoadSegmentId> const & keys,
                               TrafficInfo::Coloring const & knownColors, TrafficInfo::Coloring & result);

  // Serializes the keys of the coloring map to |result|.
  // The keys are the ids of all road segments of an mwm. Only the generator writes them
  // (into the mwm); the app does not need them to read traffic values.
  static void SerializeTrafficKeys(std::vector<RoadSegmentId> const & keys, std::vector<uint8_t> & result);

  // Throws Reader::Exception if |data| is not a complete set of keys of the latest version.
  static void DeserializeTrafficKeys(std::vector<uint8_t> const & data, std::vector<RoadSegmentId> & result);

  // The traffic values name the road segments they are for, so no keys are needed to read them.
  // A version byte, the time the values were made (a varuint of seconds since the epoch, zero if
  // they are not dated) and the number of runs are followed by the runs, all of it zlib-compressed.
  // A run is a stretch of consecutive segments of one feature in one direction with one value:
  //   varuint  the feature id minus the feature id of the previous run
  //   varuint  the index of the first segment
  //   varuint  the number of segments minus one
  //   byte     bits 0-2 the speed group, bit 3 the provenance, bit 4 the direction, bits 5-7 zero
  // The segments of |values| may come in any order but each of them only once.
  static void SerializeTrafficValues(SegmentValues const & values, uint64_t timestamp, std::vector<uint8_t> & result);

  // Throws Reader::Exception if |data| is not a complete set of values of the latest version.
  // The data comes from the network, so nothing about it is assumed.
  static void DeserializeTrafficValues(std::vector<uint8_t> const & data, SegmentValues & result, uint64_t & timestamp);

private:
  friend void UnitTest_TrafficInfo_UpdateTrafficData();
  friend void UnitTest_TrafficInfo_UpdateTrafficData_LastValueOfSegmentWins();
  friend void UnitTest_TrafficInfo_ContentHash();

  // Replaces the coloring with |values|. If a segment is there twice, its last value is used.
  void UpdateTrafficData(SegmentValues const & values);

  // The mapping from feature segments to speed groups (see speed_groups.hpp).
  Coloring m_coloring;

  // The segments of |m_coloring| whose speed groups are crowd-sourced.
  std::set<RoadSegmentId> m_crowdSourced;

  MwmSet::MwmId m_mwmId;
  Availability m_availability = Availability::Unknown;
  bool m_isNewData = false;
  uint64_t m_timestamp = 0;
  uint64_t m_serverTime = 0;
  int64_t m_currentDataVersion = 0;
};

// The answer to a request of a file of a region: the traffic file or the incidents file.
struct RegionFileResponse
{
  RegionFileStatus m_status = RegionFileStatus::Error;
  // What the server has for the region: IsAvailable for New and NotChanged, from the body for NotFound
  // (see TrafficInfo::AvailabilityFor404()), NoData without a data source or for a file that cannot be read,
  // Unknown for an error.
  TrafficInfo::Availability m_availability = TrafficInfo::Availability::Unknown;
  // The Date header of any answer, in seconds since the epoch; zero if the server did not say.
  uint64_t m_serverTime = 0;
};

// Reads a varuint of at most 10 bytes whose value fits 64 bits; throws Reader::Exception otherwise.
uint64_t ReadVarUintChecked(ReaderSource<MemReaderWithExceptions> & src);

// Inflates the zlib stream |data| of a file from the server. Throws Reader::Exception if |data| is not one
// complete stream with nothing after it, or if it inflates to more than |maxSize| bytes: a small download
// must not take all the memory.
std::vector<uint8_t> InflateRegionFile(std::vector<uint8_t> const & data, size_t maxSize);

// Reads a file from the server; throws Reader::Exception if it cannot.
using DecodeRegionFileFn = std::function<void(std::vector<uint8_t> const & data)>;

// Requests the file with |extension| of |mwmId| from GetBaseUrl(), with |etag| for "not modified", and hands a
// file that came to |decode|. The answer is New only if |decode| read the file; only then |etag| is changed.
// *NOTE* This function must not be called on the UI thread.
RegionFileResponse RequestRegionFile(MwmSet::MwmId const & mwmId, std::string_view extension, std::string & etag,
                                     int64_t currentDataVersion, DecodeRegionFileFn const & decode);
// The largest body of an answer about a region file that is read: a larger one ends the request as if the server had
// not answered, before it is all in memory. Real files are a few KB (Minneapolis, 4,324 runs: about 5 KB, and at most
// 52 KB even uncompressed); the decoders inflate to at most 12.6 MB (traffic) and 329 KB (incidents).
inline size_t constexpr kMaxRegionFileSize = 2 * 1024 * 1024;

// RequestRegionFile() of the file at |url|, of a map of |mwmVersion|.
RegionFileResponse RequestRegionFileAt(std::string const & url, int64_t mwmVersion, std::string & etag,
                                       int64_t currentDataVersion, DecodeRegionFileFn const & decode);

class TrafficObserver
{
public:
  virtual ~TrafficObserver() = default;

  virtual void OnTrafficInfoClear() = 0;
  virtual void OnTrafficInfoAdded(traffic::TrafficInfo && info) = 0;
  virtual void OnTrafficInfoRemoved(MwmSet::MwmId const & mwmId) = 0;
};

std::string DebugPrint(TrafficInfo::RoadSegmentId const & id);
std::string DebugPrint(TrafficInfo::Availability availability);
std::string DebugPrint(Provenance provenance);
std::string DebugPrint(TrafficValue const & value);
}  // namespace traffic
