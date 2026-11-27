#include "traffic/traffic_info.hpp"

#include "platform/http_client.hpp"
#include "platform/platform.hpp"
#include "platform/settings.hpp"

#include "routing_common/car_model.hpp"

#include "indexer/feature_algo.hpp"
#include "indexer/feature_processor.hpp"

#include "coding/bit_streams.hpp"
#include "coding/elias_coder.hpp"
#include "coding/files_container.hpp"
#include "coding/reader.hpp"
#include "coding/url.hpp"
#include "coding/varint.hpp"
#include "coding/write_to_sink.hpp"
#include "coding/writer.hpp"
#include "coding/zlib.hpp"

#include "base/assert.hpp"
#include "base/logging.hpp"
#include "base/string_utils.hpp"

#include <algorithm>
#include <cstddef>
#include <iterator>
#include <sstream>
#include <string>

#include "defines.hpp"
#include "private.h"

namespace traffic
{
namespace
{
bool ReadRemoteFile(std::string const & url, std::vector<uint8_t> & contents, int & errorCode)
{
  platform::HttpClient request(url);
  if (!request.RunHttpRequest())
  {
    errorCode = request.ErrorCode();
    LOG(LINFO, ("Couldn't run traffic request", url, ". Error:", errorCode));
    return false;
  }

  errorCode = request.ErrorCode();

  std::string const & result = request.ServerResponse();
  contents.resize(result.size());
  memcpy(contents.data(), result.data(), result.size());

  if (errorCode != 200)
  {
    LOG(LINFO, ("Traffic request", url, "failed. HTTP Error:", errorCode));
    return false;
  }

  return true;
}

char const kETag[] = "etag";

// The speed group takes the lower 3 bits of a traffic value, the provenance takes the upper one.
uint8_t constexpr kBitsPerValue = 4;
// Reads a varuint that takes at most 10 bytes, as any uint64_t does.
template <typename Source>
uint64_t ReadVarUintChecked(Source & src)
{
  uint64_t result = 0;
  for (uint8_t shift = 0; shift < 70; shift += 7)
  {
    auto const byte = ReadPrimitiveFromSource<uint8_t>(src);
    result |= static_cast<uint64_t>(byte & 0x7F) << shift;
    if ((byte & 0x80) == 0)
      return result;
  }
  MYTHROW(Reader::Exception, ("A number in traffic data does not end."));
}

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
      MYTHROW(Reader::Exception, ("Traffic values decompress to more than", m_maxSize, "bytes."));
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

// The keys of a large region take tens of megabytes, so only a few maps are kept.
size_t constexpr kKeysCacheCapacity = 4;

TrafficKeysCache & GetKeysCache()
{
  static TrafficKeysCache cache(kKeysCacheCapacity);
  return cache;
}
}  // namespace

std::string GetBaseUrl()
{
  std::string url;
  if (settings::Get(kBaseUrlSettingsKey, url) && !url.empty())
    return url;
  return TRAFFIC_DATA_BASE_URL;
}

void ClearKeysCache()
{
  GetKeysCache().Clear();
}

void SetBaseUrl(std::string const & url)
{
  // Another server may have keys of another build of the same map.
  GetKeysCache().Clear();

  if (url.empty())
    settings::Delete(kBaseUrlSettingsKey);
  else
    settings::Set(kBaseUrlSettingsKey, url);
}

// TrafficInfo::RoadSegmentId -----------------------------------------------------------------
TrafficInfo::RoadSegmentId::RoadSegmentId() : m_fid(0), m_idx(0), m_dir(0) {}

TrafficInfo::RoadSegmentId::RoadSegmentId(uint32_t fid, uint16_t idx, uint8_t dir) : m_fid(fid), m_idx(idx), m_dir(dir)
{}

// TrafficInfo --------------------------------------------------------------------------------

// static
uint8_t const TrafficInfo::kLatestKeysVersion = 0;
uint8_t const TrafficInfo::kLatestValuesVersion = 1;

TrafficInfo::TrafficInfo(MwmSet::MwmId const & mwmId, int64_t currentDataVersion)
  : m_mwmId(mwmId)
  , m_currentDataVersion(currentDataVersion)
{
  if (!mwmId.IsAlive())
  {
    LOG(LWARNING, ("Attempt to create a traffic info for dead mwm."));
    return;
  }
  std::string const mwmPath = mwmId.GetInfo()->GetLocalFile().GetPath(MapFileType::Map);
  try
  {
    FilesContainerR rcont(mwmPath);
    if (rcont.IsExist(TRAFFIC_KEYS_FILE_TAG))
    {
      auto reader = rcont.GetReader(TRAFFIC_KEYS_FILE_TAG);
      std::vector<uint8_t> buf(static_cast<size_t>(reader.Size()));
      reader.Read(0, buf.data(), buf.size());
      LOG(LINFO, ("Reading keys for", mwmId, "from section"));
      try
      {
        std::vector<RoadSegmentId> keys;
        DeserializeTrafficKeys(buf, keys);
        m_keys = std::make_shared<std::vector<RoadSegmentId> const>(std::move(keys));
      }
      catch (Reader::Exception const & e)
      {
        auto const info = mwmId.GetInfo();
        LOG(LINFO,
            ("Could not read traffic keys from section. MWM:", info->GetCountryName(), "Version:", info->GetVersion()));
      }
    }
    else
    {
      LOG(LINFO, ("Reading traffic keys for", mwmId, "from the web"));
      ReceiveTrafficKeys();
    }
  }
  catch (RootException const & e)
  {
    LOG(LWARNING, ("Could not initialize traffic keys"));
  }
}

// static
std::string TrafficInfo::MakeRemoteURL(std::string const & baseUrl, std::string const & name, uint64_t version)
{
  if (baseUrl.empty())
    return {};

  std::stringstream ss;
  ss << baseUrl;
  if (version != 0)
    ss << version << "/";
  ss << url::UrlEncode(name) << TRAFFIC_FILE_EXTENSION;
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

void TrafficInfo::SetTrafficKeysForTesting(std::vector<RoadSegmentId> const & keys)
{
  m_keys = std::make_shared<std::vector<RoadSegmentId> const>(keys);
  m_availability = Availability::IsAvailable;
}

bool TrafficInfo::ReceiveTrafficData(std::string & etag)
{
  // Without a data source there is nothing to request and nothing to report as an error.
  if (GetBaseUrl().empty())
  {
    m_availability = Availability::NoData;
    return false;
  }

  std::vector<TrafficValue> values;
  std::string newEtag = etag;
  switch (ReceiveTrafficValues(newEtag, values))
  {
  case ServerDataStatus::New: return CommitValues(values, newEtag, etag);
  case ServerDataStatus::NotChanged: return true;
  case ServerDataStatus::NotFound:
  case ServerDataStatus::Error: return false;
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
void TrafficInfo::SerializeTrafficValues(std::vector<TrafficValue> const & values, std::vector<uint8_t> & result)
{
  SerializeTrafficValuesForTesting(kLatestValuesVersion, values, result, values.size());
}

// static
void TrafficInfo::SerializeTrafficValuesForTesting(uint8_t version, std::vector<TrafficValue> const & values,
                                                   std::vector<uint8_t> & result)
{
  SerializeTrafficValuesForTesting(version, values, result, values.size());
}

// static
void TrafficInfo::SerializeTrafficValuesForTesting(uint8_t version, std::vector<TrafficValue> const & values,
                                                   std::vector<uint8_t> & result, uint64_t declaredCount)
{
  std::vector<uint8_t> buf;
  MemWriter<std::vector<uint8_t>> memWriter(buf);
  WriteToSink(memWriter, version);
  WriteVarUint(memWriter, declaredCount);
  {
    BitWriter<decltype(memWriter)> bitWriter(memWriter);
    auto const numSpeedGroups = static_cast<uint8_t>(SpeedGroup::Count);
    static_assert(numSpeedGroups <= 8, "A speed group's value may not fit into 3 bits");
    for (auto const & v : values)
    {
      uint8_t const group = static_cast<uint8_t>(v.m_group);
      CHECK_LESS(group, numSpeedGroups, ());
      uint8_t const provenance = v.m_provenance == Provenance::Crowd ? 1 : 0;
      bitWriter.Write(static_cast<uint8_t>(group | (provenance << 3)), kBitsPerValue);
    }
  }

  using Deflate = coding::ZLib::Deflate;
  Deflate deflate(Deflate::Format::ZLib, Deflate::Level::BestCompression);

  deflate(buf.data(), buf.size(), std::back_inserter(result));
}

// static
void TrafficInfo::DeserializeTrafficValues(std::vector<uint8_t> const & data, std::vector<TrafficValue> & result)
{
  using Inflate = coding::ZLib::Inflate;

  if (data.empty())
    MYTHROW(Reader::Exception, ("Empty traffic values."));

  std::vector<uint8_t> decompressedData;

  // A version byte, the number of values and the values themselves.
  size_t constexpr kMaxDecompressedSize = 1 + 10 + kMaxKeysCount * kBitsPerValue / 8;
  Inflate inflate(Inflate::Format::ZLib);
  if (!inflate(data.data(), data.size(), BoundedInserter(decompressedData, kMaxDecompressedSize)))
    MYTHROW(Reader::Exception, ("Traffic values are not a complete zlib stream."));

  MemReaderWithExceptions memReader(decompressedData.data(), decompressedData.size());
  ReaderSource<decltype(memReader)> src(memReader);

  auto const version = ReadPrimitiveFromSource<uint8_t>(src);
  if (version != kLatestValuesVersion)
    MYTHROW(Reader::Exception, ("Unsupported version of traffic values:", version));

  auto const n = ReadVarUintChecked(src);
  if (n > kMaxKeysCount)
    MYTHROW(Reader::Exception, ("Traffic values declare more than", kMaxKeysCount, "values."));
  uint64_t const valuesPerByte = 8 / kBitsPerValue;
  if (n > src.Size() * valuesPerByte)
    MYTHROW(Reader::Exception, ("Traffic values declare", n, "values in", src.Size(), "bytes."));

  result.resize(static_cast<size_t>(n));
  {
    BitReader<decltype(src)> bitReader(src);
    for (auto & value : result)
    {
      uint8_t const bits = bitReader.Read(kBitsPerValue);
      value.m_group = static_cast<SpeedGroup>(bits & 0x7);
      value.m_provenance = (bits >> 3) != 0 ? Provenance::Crowd : Provenance::Official;
    }
  }

  if (src.Size() != 0)
    MYTHROW(Reader::Exception, ("Unexpected", src.Size(), "bytes after traffic values."));
}

// todo(@m) This is a temporary method. Do not refactor it.
bool TrafficInfo::ReceiveTrafficKeys()
{
  if (!m_mwmId.IsAlive())
    return false;
  auto const & info = m_mwmId.GetInfo();
  if (!info)
    return false;

  if (auto cached = GetKeysCache().Get(info->GetCountryName(), info->GetVersion()))
  {
    m_keys = std::move(cached);
    return true;
  }

  std::string const url = MakeRemoteURL(GetBaseUrl(), info->GetCountryName(), info->GetVersion());

  if (url.empty())
    return false;

  std::vector<uint8_t> contents;
  int errorCode;
  if (!ReadRemoteFile(url + ".keys", contents, errorCode))
    return false;
  if (errorCode != 200)
  {
    LOG(LWARNING, ("Network error when reading keys"));
    return false;
  }

  std::vector<RoadSegmentId> keys;
  try
  {
    DeserializeTrafficKeys(contents, keys);
  }
  catch (Reader::Exception const & e)
  {
    LOG(LINFO, ("Could not read traffic keys received from server. MWM:", info->GetCountryName(),
                "Version:", info->GetVersion()));
    return false;
  }
  m_keys = std::make_shared<std::vector<RoadSegmentId> const>(std::move(keys));
  GetKeysCache().Put(info->GetCountryName(), info->GetVersion(), m_keys);
  return true;
}

TrafficInfo::ServerDataStatus TrafficInfo::ReceiveTrafficValues(std::string & etag, std::vector<TrafficValue> & values)
{
  if (!m_mwmId.IsAlive())
    return ServerDataStatus::Error;

  auto const & info = m_mwmId.GetInfo();
  if (!info)
    return ServerDataStatus::Error;

  auto const version = info->GetVersion();
  std::string const url = MakeRemoteURL(GetBaseUrl(), info->GetCountryName(), version);

  if (url.empty())
    return ServerDataStatus::Error;

  platform::HttpClient request(url);
  request.LoadHeaders(true);
  request.SetRawHeader("If-None-Match", etag);

  if (!request.RunHttpRequest() || request.ErrorCode() != 200)
    return ProcessFailure(request, version);
  try
  {
    std::string const & response = request.ServerResponse();
    std::vector<uint8_t> contents(response.cbegin(), response.cend());
    DeserializeTrafficValues(contents, values);
  }
  catch (Reader::Exception const & e)
  {
    m_availability = Availability::NoData;
    LOG(LWARNING, ("Could not read traffic values received from server. MWM:", info->GetCountryName(),
                   "Version:", info->GetVersion()));
    return ServerDataStatus::Error;
  }
  // Update ETag for this MWM.
  auto const & headers = request.GetHeaders();
  auto const it = headers.find(kETag);
  if (it != headers.end())
    etag = it->second;

  m_availability = Availability::IsAvailable;
  return ServerDataStatus::New;
}

bool TrafficInfo::CommitValues(std::vector<TrafficValue> const & values, std::string const & newEtag,
                               std::string & etag)
{
  if (!UpdateTrafficData(values))
    return false;
  etag = newEtag;
  return true;
}

bool TrafficInfo::UpdateTrafficData(std::vector<TrafficValue> const & values)
{
  m_coloring.clear();
  m_crowdSourced.clear();

  size_t const numKeys = m_keys ? m_keys->size() : 0;
  if (!m_keys || numKeys != values.size())
  {
    // Keys that do not fit the values of the server are of no use; they are requested again.
    if (m_mwmId.IsAlive())
      GetKeysCache().Remove(m_mwmId.GetInfo()->GetCountryName(), m_mwmId.GetInfo()->GetVersion());
    LOG(LWARNING, ("The number of received traffic values does not correspond to the number of keys:", numKeys,
                   "keys", values.size(), "values."));
    m_availability = Availability::NoData;
    return false;
  }

  auto const & keys = *m_keys;
  for (size_t i = 0; i < numKeys; ++i)
  {
    if (values[i].m_group == SpeedGroup::Unknown)
      continue;
    m_coloring.emplace(keys[i], values[i].m_group);
    if (values[i].m_provenance == Provenance::Crowd)
      m_crowdSourced.insert(keys[i]);
  }

  return true;
}

TrafficInfo::ServerDataStatus TrafficInfo::ProcessFailure(platform::HttpClient const & request,
                                                          int64_t const mwmVersion)
{
  switch (request.ErrorCode())
  {
  case 404: /* Not Found */
  {
    m_availability = AvailabilityFor404(request.ServerResponse(), mwmVersion, m_currentDataVersion);
    return ServerDataStatus::NotFound;
  }
  case 304: /* Not Modified */
  {
    m_availability = Availability::IsAvailable;
    return ServerDataStatus::NotChanged;
  }
  }

  m_availability = Availability::Unknown;

  return ServerDataStatus::Error;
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
// TrafficKeysCache -----------------------------------------------------------------------------
TrafficKeysCache::TrafficKeysCache(size_t capacity) : m_capacity(capacity)
{
  CHECK_GREATER(capacity, 0, ());
}

TrafficKeysCache::Keys TrafficKeysCache::Get(std::string const & countryName, int64_t version)
{
  std::lock_guard<std::mutex> lock(m_mutex);
  for (auto it = m_entries.begin(); it != m_entries.end(); ++it)
  {
    if (it->m_version == version && it->m_countryName == countryName)
    {
      m_entries.splice(m_entries.begin(), m_entries, it);
      return m_entries.front().m_keys;
    }
  }
  return nullptr;
}

void TrafficKeysCache::Put(std::string const & countryName, int64_t version, Keys keys)
{
  std::lock_guard<std::mutex> lock(m_mutex);
  m_entries.remove_if([&](Entry const & e) { return e.m_version == version && e.m_countryName == countryName; });
  m_entries.push_front({countryName, version, std::move(keys)});
  if (m_entries.size() > m_capacity)
    m_entries.pop_back();
}

void TrafficKeysCache::Remove(std::string const & countryName, int64_t version)
{
  std::lock_guard<std::mutex> lock(m_mutex);
  m_entries.remove_if([&](Entry const & e) { return e.m_version == version && e.m_countryName == countryName; });
}

void TrafficKeysCache::Clear()
{
  std::lock_guard<std::mutex> lock(m_mutex);
  m_entries.clear();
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
