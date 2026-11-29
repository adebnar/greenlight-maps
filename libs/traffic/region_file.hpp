#pragma once

#include "traffic/traffic_info.hpp"

#include "indexer/mwm_set.hpp"

#include "coding/reader.hpp"

#include <cstddef>
#include <cstdint>
#include <functional>
#include <string>
#include <string_view>
#include <vector>

// A file of a region from the traffic server, the traffic or the incidents: the request and the checked reading.
namespace traffic
{
// How a request of a file of a region ended, see RequestRegionFile().
enum class RegionFileStatus
{
  New,
  NotChanged,
  NotFound,
  Error,
};

// The URL of the file of region |name| with |extension|, such as TRAFFIC_FILE_EXTENSION.
// Returns an empty string if |baseUrl| is empty.
std::string MakeRemoteURL(std::string const & baseUrl, std::string const & name, uint64_t version,
                          std::string_view extension);

// Interprets the body of a 404 response, which is expected to hold the map data version
// the server has traffic for. Any other body means that there is no data.
TrafficInfo::Availability AvailabilityFor404(std::string const & body, int64_t mwmVersion, int64_t currentDataVersion);

// The seconds since the epoch of the Date header of an HTTP answer ("Sat, 28 Nov 2026 16:04:44 GMT"),
// zero if |date| is not one.
uint64_t ParseHttpDate(std::string_view date);

// The answer to a request of a file of a region: the traffic file or the incidents file.
struct RegionFileResponse
{
  RegionFileStatus m_status = RegionFileStatus::Error;
  // What the server has for the region: IsAvailable for New and NotChanged, from the body for NotFound
  // (see AvailabilityFor404()), NoData without a data source or for a file that cannot be read,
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
}  // namespace traffic
