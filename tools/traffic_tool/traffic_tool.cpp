// Writes traffic data files for one map file, to try the traffic layer and
// traffic-aware routing without a traffic server.
//
// The output is laid out as the app requests it:
//   <out>/<map version>/<Region>.traffic
#include "traffic_tool/jam_spec.hpp"

#include "traffic/traffic_info.hpp"
#include "traffic/traffic_roads.hpp"

#include "routing_common/car_model.hpp"

#include "indexer/classificator.hpp"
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
#include <fstream>
#include <iomanip>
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
DEFINE_string(dump_roads, "",
              "Writes the major roads of the map file to this path instead of traffic files, for matching traffic "
              "feeds to the map: one line per feature with the tab-separated feature id, one-way flag (0 or 1), "
              "class (trunk, primary or secondary), link flag (0 or 1), ref and points as <lat>,<lon> separated by "
              "semicolons. Segment i of a feature goes from point i to point i + 1.");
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

// Collects the road segments of the map file and their ends.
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

// Whether the road is a motorway (or its link) rather than another road of the trunk class.
bool IsMotorway(feature::TypesHolder const & types)
{
  static uint32_t const motorway = classif().GetTypeByPath({"highway", "motorway"});
  static uint32_t const motorwayLink = classif().GetTypeByPath({"highway", "motorway_link"});
  return types.Has(motorway) || types.Has(motorwayLink);
}

// Writes the roads that traffic feeds report on. Returns false if the file cannot be written.
bool DumpRoads(std::string const & mwmPath, std::string const & path)
{
  std::ofstream out(path);
  out << std::setprecision(7) << std::fixed;
  auto const & carModel = routing::CarModel::AllLimitsInstance();
  size_t numFeatures = 0;
  feature::ForEachFeature(mwmPath, [&](FeatureType & ft, uint32_t const fid)
  {
    feature::TypesHolder const types(ft);
    if (!traffic::IsTrafficRoad(types))
      return;

    char const * cls = nullptr;
    switch (ftypes::GetHighwayClass(types))
    {
    case ftypes::HighwayClass::Trunk: cls = IsMotorway(types) ? "motorway" : "trunk"; break;
    case ftypes::HighwayClass::Primary: cls = "primary"; break;
    case ftypes::HighwayClass::Secondary: cls = "secondary"; break;
    default:
      LOG(LWARNING, ("Skipping feature", fid, "of a road class without a name"));
      return;
    }

    ft.ParseGeometry(FeatureType::BEST_GEOMETRY);
    std::string ref = ft.GetRef();
    std::replace(ref.begin(), ref.end(), '\t', ' ');
    std::replace(ref.begin(), ref.end(), '\n', ' ');
    out << fid << '\t' << (carModel.IsOneWay(types) ? 1 : 0) << '\t' << cls << '\t'
        << (ftypes::IsLinkChecker::Instance()(types) ? 1 : 0) << '\t' << ref << '\t';
    for (size_t i = 0; i < ft.GetPointsCount(); ++i)
    {
      auto const ll = mercator::ToLatLon(ft.GetPoint(i));
      out << (i == 0 ? "" : ";") << ll.m_lat << ',' << ll.m_lon;
    }
    out << '\n';
    ++numFeatures;
  });
  out.close();
  if (!out)
  {
    std::cerr << "Cannot write " << path << std::endl;
    return false;
  }
  std::cout << path << ": " << numFeatures << " roads" << std::endl;
  return true;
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

  if (FLAGS_mwm.empty() || (FLAGS_out.empty() && FLAGS_dump_roads.empty()))
  {
    std::cerr << "--mwm and one of --out and --dump_roads are required." << std::endl;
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
    if (!FLAGS_dump_roads.empty())
      return DumpRoads(FLAGS_mwm, FLAGS_dump_roads) ? 0 : 1;
    if (version == 0)
      version = version::ReadVersionDate(GetPlatform().GetReader(FLAGS_mwm, "f"));
    ExtractSegments(FLAGS_mwm, keys, ends);
  }
  catch (RootException const & e)
  {
    std::cerr << "Cannot read " << FLAGS_mwm << ": " << e.Msg() << std::endl;
    return 1;
  }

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

  std::cout << "Region: " << region << ", map version: " << version << ", road segments: " << keys.size() << std::endl;
  for (size_t i = 0; i < jams.size(); ++i)
    std::cout << "Jam " << i + 1 << " (" << DebugPrint(jams[i].m_value.m_group) << "): " << marked[i]
              << " segments" << std::endl;

  TrafficInfo::SegmentValues segmentValues;
  for (size_t i = 0; i < keys.size(); ++i)
    if (values[i].m_group != traffic::SpeedGroup::Unknown)
      segmentValues.emplace_back(keys[i], values[i]);
  std::cout << "Segments with traffic: " << segmentValues.size() << std::endl;

  std::vector<uint8_t> valuesData;
  // Not dated: a file made by hand is for trying things out and must not expire while one does.
  TrafficInfo::SerializeTrafficValues(segmentValues, 0 /* timestamp */, valuesData);

  return WriteFile(base::JoinPath(dir, region + TRAFFIC_FILE_EXTENSION), valuesData) ? 0 : 1;
}
