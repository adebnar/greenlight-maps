// Writes traffic data files for one map file, to try the traffic layer and
// traffic-aware routing without a traffic server.
//
// The output is laid out as the app requests it:
//   <out>/<map version>/<Region>.traffic.keys
//   <out>/<map version>/<Region>.traffic
#include "traffic_tool/jam_spec.hpp"

#include "traffic/traffic_info.hpp"

#include "routing_common/car_model.hpp"

#include "indexer/classificator_loader.hpp"
#include "indexer/feature.hpp"
#include "indexer/feature_processor.hpp"
#include "indexer/ftypes_matcher.hpp"

#include "platform/mwm_version.hpp"
#include "platform/platform.hpp"

#include "coding/file_writer.hpp"
#include "coding/files_container.hpp"

#include "geometry/mercator.hpp"

#include "base/file_name_utils.hpp"
#include "base/logging.hpp"

#include <algorithm>
#include <cstdint>
#include <iostream>
#include <optional>
#include <string>
#include <utility>
#include <vector>

#include <gflags/gflags.h>

#include "defines.hpp"

DEFINE_string(mwm, "", "Path to the map file, e.g. /maps/261115/US_Minnesota_Minneapolis.mwm.");
DEFINE_string(out, "", "Directory to write the traffic files to. It is the root a traffic server would serve.");
DEFINE_string(jams, "",
              "Semicolon-separated list of <lat>,<lon>,<radius_m>,<group>[,crowd]. <group> is one of "
              "G0 G1 G2 G3 G4 G5 TempBlock. Every road segment with an end inside the circle gets the group. "
              "Later entries win where circles overlap. Without jams no segment has traffic information.");
DEFINE_string(major_roads, "",
              "Speed group for all motorways and trunk roads of the map. It is applied before the jams. "
              "It is meant for measuring the size of the files with a lot of traffic.");
DEFINE_string(resources_path, "", "Path to the app resources (the data directory of the repository).");
DEFINE_uint64(map_version, 0, "Map version to use in the output path. By default it is read from the map file.");

namespace
{
using traffic::TrafficInfo;
using traffic_tool::JamSpec;

struct SegmentEnds
{
  m2::PointD m_from;
  m2::PointD m_to;
  // A motorway or a trunk road.
  bool m_isMajorRoad = false;
};

// Collects the ends of the road segments in the order of the traffic keys of the map file.
// The traversal must match TrafficInfo::ExtractTrafficKeys().
void ExtractSegments(std::string const & mwmPath, std::vector<TrafficInfo::RoadSegmentId> & keys,
                     std::vector<SegmentEnds> & ends)
{
  auto const & carModel = routing::CarModel::AllLimitsInstance();
  feature::ForEachFeature(mwmPath, [&](FeatureType & ft, uint32_t const fid)
  {
    feature::TypesHolder const types(ft);
    if (!carModel.IsRoad(types))
      return;

    ft.ParseGeometry(FeatureType::BEST_GEOMETRY);
    auto const numPoints = static_cast<uint16_t>(ft.GetPointsCount());
    uint8_t const numDirs = carModel.IsOneWay(types) ? 1 : 2;
    bool const isMajorRoad = ftypes::GetHighwayClass(types) == ftypes::HighwayClass::Trunk;
    for (uint16_t i = 0; i + 1 < numPoints; ++i)
    {
      for (uint8_t dir = 0; dir < numDirs; ++dir)
      {
        keys.emplace_back(fid, i, dir);
        ends.push_back({ft.GetPoint(i), ft.GetPoint(i + 1), isMajorRoad});
      }
    }
  });
}

bool WriteFile(std::string const & path, std::vector<uint8_t> const & data)
{
  try
  {
    FileWriter writer(path);
    writer.Write(data.data(), data.size());
  }
  catch (RootException const & e)
  {
    std::cerr << "Cannot write " << path << ": " << e.Msg() << std::endl;
    return false;
  }
  std::cout << path << ": " << data.size() << " bytes" << std::endl;
  return true;
}

std::vector<std::string> SplitJams(std::string const & s)
{
  std::vector<std::string> result;
  size_t begin = 0;
  while (begin <= s.size())
  {
    size_t end = s.find(';', begin);
    if (end == std::string::npos)
      end = s.size();
    if (end > begin)
      result.push_back(s.substr(begin, end - begin));
    begin = end + 1;
  }
  return result;
}
}  // namespace

int main(int argc, char ** argv)
{
  gflags::SetUsageMessage("Writes traffic data files for a map file. See docs/TRAFFIC.md.");
  gflags::ParseCommandLineFlags(&argc, &argv, true);

  if (FLAGS_mwm.empty() || FLAGS_out.empty())
  {
    std::cerr << "Both --mwm and --out are required." << std::endl;
    return 1;
  }

  std::vector<JamSpec> jams;
  for (auto const & spec : SplitJams(FLAGS_jams))
  {
    auto const jam = traffic_tool::ParseJamSpec(spec);
    if (!jam)
    {
      std::cerr << "Bad jam \"" << spec << "\". Expected <lat>,<lon>,<radius_m>,<group>[,crowd]." << std::endl;
      return 1;
    }
    jams.push_back(*jam);
  }

  std::optional<traffic::SpeedGroup> majorRoadsGroup;
  if (!FLAGS_major_roads.empty())
  {
    // The group is parsed as a jam at an arbitrary place.
    auto const jam = traffic_tool::ParseJamSpec("0,0,1," + FLAGS_major_roads);
    if (!jam)
    {
      std::cerr << "Bad group \"" << FLAGS_major_roads << "\" for --major_roads." << std::endl;
      return 1;
    }
    majorRoadsGroup = jam->m_value.m_group;
  }

  if (!FLAGS_resources_path.empty())
    GetPlatform().SetResourceDir(FLAGS_resources_path);

  std::vector<TrafficInfo::RoadSegmentId> keys;
  std::vector<SegmentEnds> ends;
  uint64_t version = FLAGS_map_version;
  try
  {
    classificator::Load();
    if (version == 0)
      version = version::ReadVersionDate(GetPlatform().GetReader(FLAGS_mwm, "f"));
    ExtractSegments(FLAGS_mwm, keys, ends);
  }
  catch (RootException const & e)
  {
    std::cerr << "Cannot read " << FLAGS_mwm << ": " << e.Msg() << std::endl;
    return 1;
  }

  std::vector<TrafficInfo::RoadSegmentId> expectedKeys;
  TrafficInfo::ExtractTrafficKeys(FLAGS_mwm, expectedKeys);
  CHECK(keys == expectedKeys, ("The tool and the traffic library disagree on the traffic keys of", FLAGS_mwm));

  std::vector<m2::PointD> centers;
  std::vector<size_t> marked(jams.size());
  for (auto const & jam : jams)
    centers.push_back(mercator::FromLatLon(jam.m_center));

  auto const isInside = [&](TrafficInfo::RoadSegmentId const & id, JamSpec const & jam)
  {
    auto const keyIdx = static_cast<size_t>(&id - keys.data());
    auto const jamIdx = static_cast<size_t>(&jam - jams.data());
    auto const & center = centers[jamIdx];
    bool const inside = mercator::DistanceOnEarth(ends[keyIdx].m_from, center) <= jam.m_radiusM ||
                        mercator::DistanceOnEarth(ends[keyIdx].m_to, center) <= jam.m_radiusM;
    if (inside)
      ++marked[jamIdx];
    return inside;
  };
  auto values = traffic_tool::BuildValues(keys, isInside, jams);

  if (majorRoadsGroup)
  {
    size_t numMajor = 0;
    for (size_t i = 0; i < values.size(); ++i)
    {
      if (!ends[i].m_isMajorRoad)
        continue;
      ++numMajor;
      if (values[i].m_group == traffic::SpeedGroup::Unknown)
        values[i].m_group = *majorRoadsGroup;
    }
    std::cout << "Major roads (" << DebugPrint(*majorRoadsGroup) << "): " << numMajor << " segments" << std::endl;
  }

  std::string const region = base::FilenameWithoutExt(base::FileNameFromFullPath(FLAGS_mwm));
  std::string const dir = base::JoinPath(FLAGS_out, std::to_string(version));
  if (!Platform::MkDirRecursively(dir))
  {
    std::cerr << "Cannot create " << dir << std::endl;
    return 1;
  }

  std::cout << "Region: " << region << ", map version: " << version << ", keys: " << keys.size() << std::endl;
  for (size_t i = 0; i < jams.size(); ++i)
    std::cout << "Jam " << i + 1 << " (" << DebugPrint(jams[i].m_value.m_group) << "): " << marked[i]
              << " segments" << std::endl;

  std::vector<uint8_t> keysData;
  TrafficInfo::SerializeTrafficKeys(keys, keysData);
  std::vector<uint8_t> valuesData;
  TrafficInfo::SerializeTrafficValues(values, valuesData);

  std::string const base = base::JoinPath(dir, region + TRAFFIC_FILE_EXTENSION);
  return WriteFile(base + ".keys", keysData) && WriteFile(base, valuesData) ? 0 : 1;
}
