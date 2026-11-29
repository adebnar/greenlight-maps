#include "traffic/traffic_info.hpp"

#include "platform/http_client.hpp"
#include "platform/platform.hpp"
#include "platform/settings.hpp"

#include "routing_common/car_model.hpp"

#include "indexer/feature_algo.hpp"
#include "indexer/feature_processor.hpp"

#include "coding/bit_streams.hpp"
#include "coding/elias_coder.hpp"
#include "coding/reader.hpp"
#include "coding/url.hpp"
#include "coding/varint.hpp"
#include "coding/write_to_sink.hpp"
#include "coding/writer.hpp"
#include "coding/zlib.hpp"

#include "base/assert.hpp"
#include "base/base.hpp"
#include "base/logging.hpp"
#include "base/string_utils.hpp"
#include "base/timegm.hpp"

#include <algorithm>
#include <cctype>
#include <cstddef>
#include <iterator>
#include <limits>
#include <sstream>
#include <string>

#include "defines.hpp"
#include "private.h"

namespace traffic
{
namespace
{
char const kETag[] = "etag";
char const kDate[] = "date";

// A run of traffic values ends with a byte of flags.
uint8_t constexpr kGroupMask = 0x07;
uint8_t constexpr kCrowdFlag = 0x08;
uint8_t constexpr kReverseFlag = 0x10;
uint8_t constexpr kKnownFlags = kGroupMask | kCrowdFlag | kReverseFlag;
// The feature id, the first segment, the length and the flags take a byte each at least.
size_t constexpr kMinRunSize = 4;
// A feature id takes up to 5 bytes, a segment index and a length up to 3 bytes.
size_t constexpr kMaxRunSize = 5 + 3 + 3 + 1;
// The segment index of a road segment id takes 15 bits.
uint64_t constexpr kMaxSegmentsInFeature = uint64_t{1} << 15;

// Reads a gamma code of a value below 2^|maxBits|. coding::GammaCoder::Decode() trusts its input.
template <typename BitReaderT>
uint64_t DecodeGammaChecked(BitReaderT & reader, uint8_t maxBits)
{
  uint8_t n = 0;
  while (reader.Read(1) == 0)
    if (++n >= maxBits)
      MYTHROW(Reader::Exception, ("A code in traffic keys is longer than", maxBits, "bits."));

  uint64_t const msb = static_cast<uint64_t>(1) << n;
  return msb | reader.ReadAtMost64Bits(n);
}

// Collects the output of the decompression and stops it when the output is larger
// than any traffic data, so that a small download cannot take all the memory.
class BoundedInserter
{
public:
  using iterator_category = std::output_iterator_tag;
  using value_type = void;
  using difference_type = std::ptrdiff_t;
  using pointer = void;
  using reference = void;

  BoundedInserter(std::vector<uint8_t> & out, size_t maxSize) : m_out(&out), m_maxSize(maxSize) {}

  BoundedInserter & operator=(uint8_t value)
  {
    if (m_out->size() >= m_maxSize)
      MYTHROW(Reader::Exception, ("A region file decompresses to more than", m_maxSize, "bytes."));
    m_out->push_back(value);
    return *this;
  }
  BoundedInserter & operator*() { return *this; }
  BoundedInserter & operator++() { return *this; }
  BoundedInserter & operator++(int) { return *this; }

private:
  std::vector<uint8_t> * m_out;
  size_t m_maxSize;
};

}  // namespace

uint64_t ReadVarUintChecked(ReaderSource<MemReaderWithExceptions> & src)
{
  uint64_t result = 0;
  for (uint8_t shift = 0; shift < 64; shift += 7)
  {
    auto const byte = ReadPrimitiveFromSource<uint8_t>(src);
    // The 10th byte holds the 64th bit only.
    if (shift == 63 && byte > 1)
      MYTHROW(Reader::Exception, ("A number in traffic data does not fit 64 bits."));
    result |= static_cast<uint64_t>(byte & 0x7F) << shift;
    if ((byte & 0x80) == 0)
      return result;
  }
  UNREACHABLE();
}

bool IsAcceptableTrafficServerUrl(std::string_view url)
{
  // |a| is lower case.
  auto const equalNoCase = [](char a, char b) { return a == std::tolower(static_cast<unsigned char>(b)); };
  auto const startsWith = [url, equalNoCase](std::string_view prefix)
  { return url.size() >= prefix.size() && std::equal(prefix.begin(), prefix.end(), url.begin(), equalNoCase); };
  if (startsWith("https://"))
    return url.size() > std::string_view("https://").size();
  if (!startsWith("http://"))
    return false;

  // Only the host and the port: anything else in the authority, such as "user@", could name another host.
  auto const rest = url.substr(std::string_view("http://").size());
  auto const authority = rest.substr(0, rest.find('/'));
  auto host = authority;
  if (auto const portStart = authority.rfind(':');
      portStart != std::string_view::npos && authority.find(']', portStart) == std::string_view::npos)
  {
    auto const port = authority.substr(portStart + 1);
    if (port.empty() || !std::all_of(port.begin(), port.end(), [](char c) { return c >= '0' && c <= '9'; }))
      return false;
    host = authority.substr(0, portStart);
  }
  for (std::string_view const local : {"127.0.0.1", "localhost", "[::1]", "10.0.2.2"})
    if (host.size() == local.size() && std::equal(local.begin(), local.end(), host.begin(), equalNoCase))
      return true;
  return false;
}

std::string ChooseBaseUrl(std::string const & overrideUrl, bool isDebugBuild)
{
  if (isDebugBuild && IsAcceptableTrafficServerUrl(overrideUrl))
    return overrideUrl;
  return TRAFFIC_DATA_BASE_URL;
}

std::string GetBaseUrl()
{
  std::string url;
  settings::Get(kBaseUrlSettingsKey, url);
  return ChooseBaseUrl(url, IF_DEBUG_ELSE(true, false));
}

TrafficDebugCommand ParseTrafficDebugCommand(std::string_view query, bool isDebugBuild)
{
  using Type = TrafficDebugCommand::Type;
  std::string_view constexpr kSetServer = "?traffic-server:";
  if (query == "?no-traffic-layer")
    return {Type::LayerOff};
  if (query == "?no-traffic-server")
    return {Type::ResetServer};
  if (query == "?traffic-server")
    return {Type::ShowServer};
  if (!isDebugBuild)
    return {};
  if (query == "?traffic-layer")
    return {Type::LayerOn};
  if (query.starts_with(kSetServer))
    return {Type::SetServer, query.substr(kSetServer.size())};
  return {};
}

void SetBaseUrl(std::string const & url)
{
  if (url.empty())
    settings::Delete(kBaseUrlSettingsKey);
  else
    settings::Set(kBaseUrlSettingsKey, url);
}

// static
size_t TrafficInfo::ColoringMemorySize(size_t numSegments)
{
  // A node of a red-black tree: three links and a colour, then the value; malloc gives a multiple of 16 bytes.
  struct Node
  {
    void * m_links[3];
    int m_color;
    Coloring::value_type m_value;
  };
  size_t constexpr kNodeSize = (sizeof(Node) + 15) / 16 * 16;
  return numSegments * kNodeSize;
}

// TrafficInfo::RoadSegmentId -----------------------------------------------------------------
TrafficInfo::RoadSegmentId::RoadSegmentId() : m_fid(0), m_idx(0), m_dir(0) {}

TrafficInfo::RoadSegmentId::RoadSegmentId(uint32_t fid, uint16_t idx, uint8_t dir) : m_fid(fid), m_idx(idx), m_dir(dir)
{}

// TrafficInfo --------------------------------------------------------------------------------

// static
uint8_t const TrafficInfo::kLatestKeysVersion = 0;
uint8_t const TrafficInfo::kLatestValuesVersion = 3;

TrafficInfo::TrafficInfo(MwmSet::MwmId const & mwmId, int64_t currentDataVersion)
  : m_mwmId(mwmId)
  , m_currentDataVersion(currentDataVersion)
{
  if (!mwmId.IsAlive())
    LOG(LWARNING, ("Attempt to create a traffic info for dead mwm."));
}

// static
std::string TrafficInfo::MakeRemoteURL(std::string const & baseUrl, std::string const & name, uint64_t version,
                                       std::string_view extension)
{
  if (baseUrl.empty())
    return {};

  std::stringstream ss;
  ss << baseUrl;
  if (version != 0)
    ss << version << "/";
  ss << url::UrlEncode(name) << extension;
  return ss.str();
}

// static
TrafficInfo::Availability TrafficInfo::AvailabilityFor404(std::string const & body, int64_t mwmVersion,
                                                          int64_t currentDataVersion)
{
  int64_t version = 0;
  if (!strings::to_int(body.c_str(), version))
    return Availability::NoData;

  if (version > mwmVersion && version <= currentDataVersion)
    return Availability::ExpiredData;
  if (version > currentDataVersion)
    return Availability::ExpiredApp;
  return Availability::NoData;
}

// static
TrafficInfo TrafficInfo::BuildForTesting(Coloring && coloring)
{
  TrafficInfo info;
  info.m_coloring = std::move(coloring);
  return info;
}

// static
bool TrafficInfo::IsOutdated(uint64_t timestamp, uint64_t now)
{
  return timestamp != 0 && now > timestamp && now - timestamp > kMaxDataAgeSec;
}

// static
uint64_t TrafficInfo::ParseHttpDate(std::string_view date)
{
  // The one format servers send (RFC 9110, IMF-fixdate): "Sat, 28 Nov 2026 16:04:44 GMT".
  strings::Trim(date);
  size_t constexpr kLength = 29;
  if (date.size() != kLength || date.substr(3, 2) != ", " || date[7] != ' ' || date[11] != ' ' || date[16] != ' ' ||
      date[19] != ':' || date[22] != ':' || date.substr(25) != " GMT")
  {
    return 0;
  }

  auto const number = [&date](size_t pos, size_t count, int & result)
  {
    result = 0;
    for (size_t i = pos; i < pos + count; ++i)
    {
      if (date[i] < '0' || date[i] > '9')
        return false;
      result = result * 10 + (date[i] - '0');
    }
    return true;
  };

  static constexpr std::string_view kMonths = "JanFebMarAprMayJunJulAugSepOctNovDec";
  auto const monthPos = kMonths.find(date.substr(8, 3));
  int day, year, hour, min, sec;
  if (monthPos == std::string_view::npos || monthPos % 3 != 0 || !number(5, 2, day) || !number(12, 4, year) ||
      !number(17, 2, hour) || !number(20, 2, min) || !number(23, 2, sec))
  {
    return 0;
  }
  int const month = static_cast<int>(monthPos / 3) + 1;
  if (year < 1970 || day < 1 || day > base::DaysOfMonth(year, month) || hour > 23 || min > 59 || sec > 60)
    return 0;

  auto const time = base::TimeGM(year, month, day, hour, min, sec);
  return time > 0 ? static_cast<uint64_t>(time) : 0;
}

uint64_t TrafficInfo::GetContentHash() const
{
  // FNV-1a over the segments in their order, which is that of the map.
  uint64_t hash = 14695981039346656037ULL;
  auto const add = [&hash](uint64_t value)
  {
    for (int i = 0; i < 8; ++i)
    {
      hash ^= (value >> (8 * i)) & 0xFF;
      hash *= 1099511628211ULL;
    }
  };
  for (auto const & [id, group] : m_coloring)
  {
    add((uint64_t{id.GetFid()} << 16) | (uint64_t{id.GetIdx()} << 1) | id.GetDir());
    add((uint64_t{static_cast<uint8_t>(group)} << 1) | (m_crowdSourced.contains(id) ? 1 : 0));
  }
  return hash;
}

bool TrafficInfo::ReceiveTrafficData(std::string & etag)
{
  SegmentValues values;
  m_isNewData = false;
  m_timestamp = 0;
  auto const response = RequestRegionFile(m_mwmId, TRAFFIC_FILE_EXTENSION, etag, m_currentDataVersion,
                                          [&](std::vector<uint8_t> const & data)
  { DeserializeTrafficValues(data, values, m_timestamp); });
  m_serverTime = response.m_serverTime;
  m_availability = response.m_availability;
  switch (response.m_status)
  {
  case RegionFileStatus::New:
    UpdateTrafficData(values);
    m_isNewData = true;
    return true;
  case RegionFileStatus::NotChanged: return true;
  case RegionFileStatus::NotFound:
  case RegionFileStatus::Error: return false;
  }
  return false;
}

bool TrafficInfo::IsCrowdSourced(RoadSegmentId const & id) const
{
  return m_crowdSourced.contains(id);
}

SpeedGroup TrafficInfo::GetSpeedGroup(RoadSegmentId const & id) const
{
  auto const it = m_coloring.find(id);
  if (it == m_coloring.cend())
    return SpeedGroup::Unknown;
  return it->second;
}

// static
void TrafficInfo::ExtractTrafficKeys(std::string const & mwmPath, std::vector<RoadSegmentId> & result)
{
  result.clear();
  feature::ForEachFeature(mwmPath, [&](FeatureType & ft, uint32_t const fid)
  {
    feature::TypesHolder const types(ft);
    if (!routing::CarModel::AllLimitsInstance().IsRoad(types))
      return;

    ft.ParseGeometry(FeatureType::BEST_GEOMETRY);
    auto const numPoints = static_cast<uint16_t>(ft.GetPointsCount());
    uint8_t const numDirs = routing::CarModel::AllLimitsInstance().IsOneWay(types) ? 1 : 2;
    for (uint16_t i = 0; i + 1 < numPoints; ++i)
      for (uint8_t dir = 0; dir < numDirs; ++dir)
        result.emplace_back(fid, i, dir);
  });

  ASSERT(std::is_sorted(result.begin(), result.end()), ());
}

// static
void TrafficInfo::CombineColorings(std::vector<TrafficInfo::RoadSegmentId> const & keys,
                                   TrafficInfo::Coloring const & knownColors, TrafficInfo::Coloring & result)
{
  result.clear();
  size_t numKnown = 0;
  size_t numUnknown = 0;
#ifdef DEBUG
  size_t numUnexpectedKeys = knownColors.size();
#endif
  for (auto const & key : keys)
  {
    auto it = knownColors.find(key);
    if (it == knownColors.end())
    {
      result[key] = SpeedGroup::Unknown;
      ++numUnknown;
    }
    else
    {
      result[key] = it->second;
      ASSERT_GREATER(numUnexpectedKeys--, 0, ());
      ++numKnown;
    }
  }

  LOG(LINFO, ("Road segments: known/unknown/total =", numKnown, numUnknown, numKnown + numUnknown));
  ASSERT_EQUAL(numUnexpectedKeys, 0, ());
}

// static
void TrafficInfo::SerializeTrafficKeys(std::vector<RoadSegmentId> const & keys, std::vector<uint8_t> & result)
{
  std::vector<uint32_t> fids;
  std::vector<size_t> numSegs;
  std::vector<bool> oneWay;
  for (size_t i = 0; i < keys.size();)
  {
    size_t j = i;
    while (j < keys.size() && keys[i].m_fid == keys[j].m_fid)
      ++j;

    bool ow = true;
    for (size_t k = i; k < j; ++k)
    {
      if (keys[k].m_dir == RoadSegmentId::kReverseDirection)
      {
        ow = false;
        break;
      }
    }

    auto const numDirs = ow ? 1 : 2;
    size_t numSegsForThisFid = j - i;
    CHECK_GREATER(numDirs, 0, ());
    CHECK_EQUAL(numSegsForThisFid % numDirs, 0, ());
    numSegsForThisFid /= numDirs;

    fids.push_back(keys[i].m_fid);
    numSegs.push_back(numSegsForThisFid);
    oneWay.push_back(ow);

    i = j;
  }

  MemWriter<std::vector<uint8_t>> memWriter(result);
  WriteToSink(memWriter, kLatestKeysVersion);
  WriteVarUint(memWriter, fids.size());

  {
    BitWriter<decltype(memWriter)> bitWriter(memWriter);

    uint32_t prevFid = 0;
    for (auto const & fid : fids)
    {
      uint64_t const fidDiff = static_cast<uint64_t>(fid - prevFid);
      bool ok = coding::GammaCoder::Encode(bitWriter, fidDiff + 1);
      ASSERT(ok, ());
      UNUSED_VALUE(ok);
      prevFid = fid;
    }

    for (auto const & s : numSegs)
    {
      bool ok = coding::GammaCoder::Encode(bitWriter, s + 1);
      ASSERT(ok, ());
      UNUSED_VALUE(ok);
    }

    for (auto const val : oneWay)
      bitWriter.Write(val ? 1 : 0, 1 /* numBits */);
  }
}

// static
void TrafficInfo::DeserializeTrafficKeys(std::vector<uint8_t> const & data,
                                         std::vector<TrafficInfo::RoadSegmentId> & result)
{
  MemReaderWithExceptions memReader(data.data(), data.size());
  ReaderSource<decltype(memReader)> src(memReader);
  auto const version = ReadPrimitiveFromSource<uint8_t>(src);
  if (version != kLatestKeysVersion)
    MYTHROW(Reader::Exception, ("Unsupported version of traffic keys:", version));

  auto const n64 = ReadVarUintChecked(src);
  // Each feature takes at least three bits: its id, its number of segments and its one-way flag.
  if (n64 > src.Size() * 8 / 3)
    MYTHROW(Reader::Exception, ("Traffic keys declare", n64, "features in", src.Size(), "bytes."));
  auto const n = static_cast<size_t>(n64);

  std::vector<uint32_t> fids(n);
  std::vector<size_t> numSegs(n);
  std::vector<bool> oneWay(n);

  {
    BitReader<decltype(src)> bitReader(src);
    uint32_t prevFid = 0;
    for (size_t i = 0; i < n; ++i)
    {
      prevFid += static_cast<uint32_t>(DecodeGammaChecked(bitReader, 33 /* maxBits */) - 1);
      fids[i] = prevFid;
    }

    // The segment index of a key takes 15 bits.
    for (size_t i = 0; i < n; ++i)
      numSegs[i] = static_cast<size_t>(DecodeGammaChecked(bitReader, 17 /* maxBits */) - 1);

    for (size_t i = 0; i < n; ++i)
      oneWay[i] = bitReader.Read(1) > 0;
  }

  if (src.Size() != 0)
    MYTHROW(Reader::Exception, ("Unexpected", src.Size(), "bytes after traffic keys."));

  size_t numKeys = 0;
  for (size_t i = 0; i < n; ++i)
  {
    if (numSegs[i] > (1 << 15))
      MYTHROW(Reader::Exception, ("Traffic keys declare", numSegs[i], "segments for feature", fids[i]));
    numKeys += numSegs[i] * (oneWay[i] ? 1 : 2);
    if (numKeys > kMaxKeysCount)
      MYTHROW(Reader::Exception, ("Traffic keys declare more than", kMaxKeysCount, "segments."));
  }

  result.clear();
  result.reserve(numKeys);
  for (size_t i = 0; i < n; ++i)
  {
    auto const fid = fids[i];
    uint8_t numDirs = oneWay[i] ? 1 : 2;
    for (size_t j = 0; j < numSegs[i]; ++j)
    {
      for (uint8_t dir = 0; dir < numDirs; ++dir)
      {
        RoadSegmentId key(fid, j, dir);
        result.push_back(key);
      }
    }
  }
}

// static
void TrafficInfo::SerializeTrafficValues(SegmentValues const & values, uint64_t timestamp,
                                         std::vector<uint8_t> & result)
{
  // Consecutive segments of one direction of a feature follow each other in this order.
  SegmentValues sorted = values;
  std::sort(sorted.begin(), sorted.end(), [](SegmentValue const & a, SegmentValue const & b)
  {
    auto const & l = a.first;
    auto const & r = b.first;
    if (l.m_fid != r.m_fid)
      return l.m_fid < r.m_fid;
    if (l.m_dir != r.m_dir)
      return l.m_dir < r.m_dir;
    return l.m_idx < r.m_idx;
  });

  std::vector<uint8_t> runs;
  MemWriter<std::vector<uint8_t>> runsWriter(runs);
  uint64_t numRuns = 0;
  uint32_t prevFid = 0;
  for (size_t i = 0; i < sorted.size();)
  {
    auto const & first = sorted[i].first;
    auto const & value = sorted[i].second;
    size_t j = i + 1;
    for (; j < sorted.size(); ++j)
    {
      auto const & id = sorted[j].first;
      CHECK(!(id == sorted[j - 1].first), ("A road segment has two traffic values:", id));
      if (id.m_fid != first.m_fid || id.m_dir != first.m_dir || id.m_idx != first.m_idx + (j - i) ||
          sorted[j].second != value)
      {
        break;
      }
    }

    auto const group = static_cast<uint8_t>(value.m_group);
    CHECK_LESS(group, static_cast<uint8_t>(SpeedGroup::Count), ());
    static_assert(static_cast<uint8_t>(SpeedGroup::Count) <= kGroupMask + 1, "A speed group must fit into 3 bits");
    uint8_t flags = group;
    if (value.m_provenance == Provenance::Crowd)
      flags |= kCrowdFlag;
    if (first.m_dir == RoadSegmentId::kReverseDirection)
      flags |= kReverseFlag;

    WriteVarUint(runsWriter, first.m_fid - prevFid);
    WriteVarUint(runsWriter, static_cast<uint32_t>(first.m_idx));
    WriteVarUint(runsWriter, static_cast<uint32_t>(j - i - 1));
    WriteToSink(runsWriter, flags);

    prevFid = first.m_fid;
    ++numRuns;
    i = j;
  }

  std::vector<uint8_t> buf;
  MemWriter<std::vector<uint8_t>> memWriter(buf);
  WriteToSink(memWriter, kLatestValuesVersion);
  WriteVarUint(memWriter, timestamp);
  WriteVarUint(memWriter, numRuns);
  memWriter.Write(runs.data(), runs.size());

  using Deflate = coding::ZLib::Deflate;
  Deflate deflate(Deflate::Format::ZLib, Deflate::Level::BestCompression);

  deflate(buf.data(), buf.size(), std::back_inserter(result));
}

// static
void TrafficInfo::DeserializeTrafficValues(std::vector<uint8_t> const & data, SegmentValues & result,
                                           uint64_t & timestamp)
{
  // A version byte, the timestamp, the number of runs and the runs themselves.
  size_t constexpr kMaxDecompressedSize = 1 + 10 + 10 + kMaxSegmentsCount * kMaxRunSize;
  auto const decompressedData = InflateRegionFile(data, kMaxDecompressedSize);

  MemReaderWithExceptions memReader(decompressedData.data(), decompressedData.size());
  ReaderSource<decltype(memReader)> src(memReader);

  auto const version = ReadPrimitiveFromSource<uint8_t>(src);
  if (version != kLatestValuesVersion)
    MYTHROW(Reader::Exception, ("Unsupported version of traffic values:", version));

  auto const madeAt = ReadVarUintChecked(src);

  auto const numRuns = ReadVarUintChecked(src);
  if (numRuns > src.Size() / kMinRunSize)
    MYTHROW(Reader::Exception, ("Traffic values declare", numRuns, "runs in", src.Size(), "bytes."));

  SegmentValues values;
  uint64_t fid = 0;
  for (uint64_t i = 0; i < numRuns; ++i)
  {
    // The checks come before the sums, so a sum cannot overflow.
    auto const fidDiff = ReadVarUintChecked(src);
    if (fidDiff > std::numeric_limits<uint32_t>::max() - fid)
      MYTHROW(Reader::Exception, ("A feature id in traffic values does not fit 32 bits."));
    fid += fidDiff;

    auto const firstIdx = ReadVarUintChecked(src);
    auto const lastIdxDiff = ReadVarUintChecked(src);
    if (firstIdx >= kMaxSegmentsInFeature || lastIdxDiff >= kMaxSegmentsInFeature - firstIdx)
      MYTHROW(Reader::Exception, ("Traffic values go beyond the last segment of feature", fid));
    auto const count = lastIdxDiff + 1;

    auto const flags = ReadPrimitiveFromSource<uint8_t>(src);
    if ((flags & ~kKnownFlags) != 0)
      MYTHROW(Reader::Exception, ("Unknown flags in traffic values:", flags));

    if (values.size() + count > kMaxSegmentsCount)
      MYTHROW(Reader::Exception, ("Traffic values are for more than", kMaxSegmentsCount, "segments."));

    TrafficValue const value{static_cast<SpeedGroup>(flags & kGroupMask),
                             (flags & kCrowdFlag) != 0 ? Provenance::Crowd : Provenance::Official};
    uint8_t const dir =
        (flags & kReverseFlag) != 0 ? RoadSegmentId::kReverseDirection : RoadSegmentId::kForwardDirection;
    for (uint64_t idx = firstIdx; idx < firstIdx + count; ++idx)
      values.emplace_back(RoadSegmentId(static_cast<uint32_t>(fid), static_cast<uint16_t>(idx), dir), value);
  }

  if (src.Size() != 0)
    MYTHROW(Reader::Exception, ("Unexpected", src.Size(), "bytes after traffic values."));

  result = std::move(values);
  timestamp = madeAt;
}

void TrafficInfo::UpdateTrafficData(SegmentValues const & values)
{
  m_coloring.clear();
  m_crowdSourced.clear();

  for (auto const & [id, value] : values)
  {
    m_coloring.erase(id);
    m_crowdSourced.erase(id);
    if (value.m_group == SpeedGroup::Unknown)
      continue;
    m_coloring.emplace(id, value.m_group);
    if (value.m_provenance == Provenance::Crowd)
      m_crowdSourced.insert(id);
  }
}

std::vector<uint8_t> InflateRegionFile(std::vector<uint8_t> const & data, size_t maxSize)
{
  using Inflate = coding::ZLib::Inflate;

  if (data.empty())
    MYTHROW(Reader::Exception, ("An empty region file."));

  std::vector<uint8_t> result;
  Inflate inflate(Inflate::Format::ZLib);
  // False also if there are bytes after the end of the stream.
  if (!inflate(data.data(), data.size(), BoundedInserter(result, maxSize)))
    MYTHROW(Reader::Exception, ("A region file is not a complete zlib stream."));
  return result;
}

RegionFileResponse RequestRegionFile(MwmSet::MwmId const & mwmId, std::string_view extension, std::string & etag,
                                     int64_t currentDataVersion, DecodeRegionFileFn const & decode)
{
  RegionFileResponse response;
  // Without a data source there is nothing to request and nothing to report as an error.
  auto const baseUrl = GetBaseUrl();
  if (baseUrl.empty())
  {
    response.m_availability = TrafficInfo::Availability::NoData;
    return response;
  }

  if (!mwmId.IsAlive())
    return response;

  auto const & info = mwmId.GetInfo();
  if (!info)
    return response;

  auto const version = info->GetVersion();
  return RequestRegionFileAt(TrafficInfo::MakeRemoteURL(baseUrl, info->GetCountryName(), version, extension), version,
                             etag, currentDataVersion, decode);
}

RegionFileResponse RequestRegionFileAt(std::string const & url, int64_t mwmVersion, std::string & etag,
                                       int64_t currentDataVersion, DecodeRegionFileFn const & decode)
{
  RegionFileResponse response;
  platform::HttpClient request(url);
  request.LoadHeaders(true);
  request.SetRawHeader("If-None-Match", etag);
  // The body is read as it comes, so that a hostile server cannot fill the memory: past the limit the transport stops.
  std::string body;
  bool isTooLarge = false;
  request.SetDataHandler([&body, &isTooLarge](void const * data, size_t size)
  {
    isTooLarge = size > kMaxRegionFileSize - body.size();
    if (!isTooLarge)
      body.append(static_cast<char const *>(data), size);
    return !isTooLarge;
  });

  if (!request.RunHttpRequest())
  {
    if (isTooLarge)
      LOG(LWARNING, ("The answer of", url, "is larger than", kMaxRegionFileSize, "bytes."));
    return response;
  }

  // Of any answer: "not modified" comes with the time of the server as well.
  auto const & headers = request.GetHeaders();
  if (auto const date = headers.find(kDate); date != headers.end())
    response.m_serverTime = TrafficInfo::ParseHttpDate(date->second);

  switch (request.ErrorCode())
  {
  case 200:
  {
    try
    {
      decode(std::vector<uint8_t>(body.cbegin(), body.cend()));
    }
    catch (Reader::Exception const & e)
    {
      response.m_availability = TrafficInfo::Availability::NoData;
      LOG(LWARNING, ("Could not read", url, e.Msg()));
      return response;
    }
    response.m_status = RegionFileStatus::New;
    response.m_availability = TrafficInfo::Availability::IsAvailable;
    // The tag of an earlier answer does not describe this one.
    auto const it = headers.find(kETag);
    etag = it != headers.end() ? it->second : std::string();
    break;
  }
  case 304: /* Not Modified */
    response.m_status = RegionFileStatus::NotChanged;
    response.m_availability = TrafficInfo::Availability::IsAvailable;
    break;
  case 404: /* Not Found */
    response.m_status = RegionFileStatus::NotFound;
    response.m_availability = TrafficInfo::AvailabilityFor404(body, mwmVersion, currentDataVersion);
    break;
  }
  return response;
}

std::string DebugPrint(TrafficInfo::RoadSegmentId const & id)
{
  std::string const dir = id.m_dir == TrafficInfo::RoadSegmentId::kForwardDirection ? "Forward" : "Backward";
  std::ostringstream oss;
  oss << "RoadSegmentId ["
      << " fid = " << id.m_fid << " idx = " << id.m_idx << " dir = " << dir << " ]";
  return oss.str();
}
std::string DebugPrint(TrafficInfo::Availability availability)
{
  switch (availability)
  {
  case TrafficInfo::Availability::IsAvailable: return "IsAvailable";
  case TrafficInfo::Availability::NoData: return "NoData";
  case TrafficInfo::Availability::ExpiredData: return "ExpiredData";
  case TrafficInfo::Availability::ExpiredApp: return "ExpiredApp";
  case TrafficInfo::Availability::Unknown: return "Unknown";
  }
  UNREACHABLE();
}
std::string DebugPrint(Provenance provenance)
{
  switch (provenance)
  {
  case Provenance::Official: return "Official";
  case Provenance::Crowd: return "Crowd";
  }
  UNREACHABLE();
}

std::string DebugPrint(TrafficValue const & value)
{
  return "TrafficValue [ " + DebugPrint(value.m_group) + ", " + DebugPrint(value.m_provenance) + " ]";
}
}  // namespace traffic
