#include "traffic/region_file.hpp"

#include "traffic/traffic_server_url.hpp"

#include "platform/http_client.hpp"

#include "coding/url.hpp"
#include "coding/zlib.hpp"

#include "base/assert.hpp"
#include "base/logging.hpp"
#include "base/string_utils.hpp"
#include "base/timegm.hpp"

#include <cstddef>
#include <iterator>
#include <sstream>

namespace traffic
{
namespace
{
char const kETag[] = "etag";
char const kDate[] = "date";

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

std::string MakeRemoteURL(std::string const & baseUrl, std::string const & name, uint64_t version,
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

TrafficInfo::Availability AvailabilityFor404(std::string const & body, int64_t mwmVersion, int64_t currentDataVersion)
{
  int64_t version = 0;
  if (!strings::to_int(body.c_str(), version))
    return TrafficInfo::Availability::NoData;

  if (version > mwmVersion && version <= currentDataVersion)
    return TrafficInfo::Availability::ExpiredData;
  if (version > currentDataVersion)
    return TrafficInfo::Availability::ExpiredApp;
  return TrafficInfo::Availability::NoData;
}

uint64_t ParseHttpDate(std::string_view date)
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
  return RequestRegionFileAt(MakeRemoteURL(baseUrl, info->GetCountryName(), version, extension), version, etag,
                             currentDataVersion, decode);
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
    response.m_serverTime = ParseHttpDate(date->second);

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
    response.m_availability = AvailabilityFor404(body, mwmVersion, currentDataVersion);
    break;
  }
  return response;
}
}  // namespace traffic
