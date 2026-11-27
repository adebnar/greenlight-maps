#pragma once

#include "traffic/speed_groups.hpp"

#include "indexer/mwm_set.hpp"

#include <cstdint>
#include <list>
#include <map>
#include <memory>
#include <mutex>
#include <set>
#include <string>
#include <string_view>
#include <vector>

namespace platform
{
class HttpClient;
}

namespace traffic
{
inline constexpr std::string_view kBaseUrlSettingsKey = "TrafficBaseUrl";

// Returns the runtime override of the traffic data URL if it is set, TRAFFIC_DATA_BASE_URL otherwise.
// An empty result means that there is no traffic data source.
std::string GetBaseUrl();
// Sets the runtime override of the traffic data URL. An empty |url| removes the override.
void SetBaseUrl(std::string const & url);
// Frees the traffic keys kept in memory. They are downloaded again when they are needed.
void ClearKeysCache();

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
  // No map has more road segments than this; anything above it is not traffic data.
  static size_t constexpr kMaxKeysCount = size_t{1} << 25;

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

  TrafficInfo() = default;

  TrafficInfo(MwmSet::MwmId const & mwmId, int64_t currentDataVersion);

  // Returns an empty string if |baseUrl| is empty.
  static std::string MakeRemoteURL(std::string const & baseUrl, std::string const & name, uint64_t version);

  // Interprets the body of a 404 response, which is expected to hold the map data version
  // the server has traffic for. Any other body means that there is no data.
  static Availability AvailabilityFor404(std::string const & body, int64_t mwmVersion, int64_t currentDataVersion);

  static TrafficInfo BuildForTesting(Coloring && coloring);
  void SetTrafficKeysForTesting(std::vector<RoadSegmentId> const & keys);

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

  // Extracts RoadSegmentIds from mwm and stores them in a sorted order.
  static void ExtractTrafficKeys(std::string const & mwmPath, std::vector<RoadSegmentId> & result);

  // Adds the unknown values to the partially known coloring map |knownColors|
  // so that the keys of the resulting map are exactly |keys|.
  static void CombineColorings(std::vector<TrafficInfo::RoadSegmentId> const & keys,
                               TrafficInfo::Coloring const & knownColors, TrafficInfo::Coloring & result);

  // Serializes the keys of the coloring map to |result|.
  // The keys are road segments ids which do not change during
  // an mwm's lifetime so there's no point in downloading them every time.
  // todo(@m) Document the format.
  static void SerializeTrafficKeys(std::vector<RoadSegmentId> const & keys, std::vector<uint8_t> & result);

  // Throws Reader::Exception if |data| is not a complete set of keys of the latest version.
  static void DeserializeTrafficKeys(std::vector<uint8_t> const & data, std::vector<RoadSegmentId> & result);

  // The values are stored as a version byte, the number of values and 4 bits per value:
  // the speed group in the lower 3 bits and the provenance in the upper bit. All of it is zlib-compressed.
  static void SerializeTrafficValues(std::vector<TrafficValue> const & values, std::vector<uint8_t> & result);

  // Writes |version| and |declaredCount| as given, to make data that the deserializer must reject.
  static void SerializeTrafficValuesForTesting(uint8_t version, std::vector<TrafficValue> const & values,
                                               std::vector<uint8_t> & result);
  static void SerializeTrafficValuesForTesting(uint8_t version, std::vector<TrafficValue> const & values,
                                               std::vector<uint8_t> & result, uint64_t declaredCount);

  // Throws Reader::Exception if |data| is not a complete set of values of the latest version.
  // The data comes from the network, so nothing about it is assumed.
  static void DeserializeTrafficValues(std::vector<uint8_t> const & data, std::vector<TrafficValue> & result);

private:
  enum class ServerDataStatus
  {
    New,
    NotChanged,
    NotFound,
    Error,
  };

  friend void UnitTest_TrafficInfo_UpdateTrafficData();
  friend void UnitTest_TrafficInfo_CountMismatchIsNoData();
  friend void UnitTest_TrafficInfo_ValuesWithoutKeysAreNoData();
  friend void UnitTest_TrafficInfo_ETagIsKeptOnlyForUsedValues();

  // todo(@m) A temporary method. Remove it once the keys are added
  // to the generator and the data is regenerated.
  bool ReceiveTrafficKeys();

  // Tries to read the values of the Coloring map from server into |values|.
  // Returns result of communicating with server as ServerDataStatus.
  // Otherwise, returns false and does not change m_coloring.
  ServerDataStatus ReceiveTrafficValues(std::string & etag, std::vector<TrafficValue> & values);

  // Updates the coloring and changes the availability status if needed.
  bool UpdateTrafficData(std::vector<TrafficValue> const & values);

  // Applies |values| received with |newEtag|. |etag| is changed only if the values were applied.
  bool CommitValues(std::vector<TrafficValue> const & values, std::string const & newEtag, std::string & etag);

  ServerDataStatus ProcessFailure(platform::HttpClient const & request, int64_t const mwmVersion);

  // The mapping from feature segments to speed groups (see speed_groups.hpp).
  Coloring m_coloring;

  // The segments of |m_coloring| whose speed groups are crowd-sourced.
  std::set<RoadSegmentId> m_crowdSourced;

  // The keys of the coloring map. The values are downloaded periodically
  // and combined with the keys to form m_coloring.
  // *NOTE* The values must be received in the exact same order that the
  // keys are saved in.
  std::shared_ptr<std::vector<RoadSegmentId> const> m_keys;

  MwmSet::MwmId m_mwmId;
  Availability m_availability = Availability::Unknown;
  int64_t m_currentDataVersion = 0;
};

// Keeps the traffic keys of the most recently used maps, so they are downloaded once per app run
// and not with every traffic update. The keys of a map take about 8 bytes per road segment.
// Thread-safe.
class TrafficKeysCache
{
public:
  using Keys = std::shared_ptr<std::vector<TrafficInfo::RoadSegmentId> const>;

  explicit TrafficKeysCache(size_t capacity);

  // Returns nullptr if there are no keys for the map.
  Keys Get(std::string const & countryName, int64_t version);
  void Put(std::string const & countryName, int64_t version, Keys keys);
  void Remove(std::string const & countryName, int64_t version);
  void Clear();

private:
  struct Entry
  {
    std::string m_countryName;
    int64_t m_version;
    Keys m_keys;
  };

  size_t const m_capacity;
  std::mutex m_mutex;
  // The most recently used entry is the first one.
  std::list<Entry> m_entries;
};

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
