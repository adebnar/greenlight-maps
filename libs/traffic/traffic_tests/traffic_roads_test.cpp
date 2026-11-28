#include "testing/testing.hpp"

#include "traffic/traffic_roads.hpp"

#include "indexer/classificator.hpp"
#include "indexer/classificator_loader.hpp"
#include "indexer/feature_data.hpp"

#include <initializer_list>

namespace traffic_roads_test
{
UNIT_TEST(TrafficRoads_IsTrafficRoad)
{
  classificator::Load();
  auto const types = [](char const * highway)
  {
    feature::TypesHolder holder(feature::GeomType::Line);
    holder.Add(classif().GetTypeByPath({"highway", highway}));
    return holder;
  };

  for (auto const * highway : {"motorway", "trunk", "primary", "secondary", "motorway_link", "trunk_link",
                               "primary_link", "secondary_link"})
    TEST(traffic::IsTrafficRoad(types(highway)), (highway));
  for (auto const * highway : {"tertiary", "residential", "service"})
    TEST(!traffic::IsTrafficRoad(types(highway)), (highway));
}
}  // namespace traffic_roads_test
