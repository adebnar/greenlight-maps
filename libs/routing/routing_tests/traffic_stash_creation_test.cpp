#include "testing/testing.hpp"

#include "routing/index_router.hpp"
#include "routing/traffic_stash.hpp"
#include "routing/vehicle_mask.hpp"

#include "routing_common/num_mwm_id.hpp"

#include "traffic/traffic_cache.hpp"

#include "indexer/classificator_loader.hpp"
#include "indexer/data_source.hpp"

#include "platform/country_file.hpp"

#include "geometry/tree4d.hpp"

#include <memory>
#include <string>

namespace traffic_stash_creation_test
{
// Only car routes take traffic into account.
UNIT_TEST(CreateTrafficStash_CarOnly)
{
  traffic::TrafficCache cache;
  auto ids = std::make_shared<routing::NumMwmIds>();
  TEST(routing::CreateTrafficStash(routing::VehicleType::Car, ids, cache) != nullptr, ());
  for (auto const t : {routing::VehicleType::Pedestrian, routing::VehicleType::Bicycle, routing::VehicleType::Transit})
    TEST(routing::CreateTrafficStash(t, ids, cache) == nullptr, (t));
}

// A traffic update recalculates the route of a traffic sensitive router and rescales its times with car factors.
UNIT_TEST(IndexRouter_TrafficSensitive_CarOnly)
{
  classificator::Load();
  traffic::TrafficCache cache;
  FrozenDataSource dataSource;
  auto ids = std::make_shared<routing::NumMwmIds>();
  ids->RegisterFile(platform::CountryFile("TestCountry"));
  auto const isSensitive = [&](routing::VehicleType type)
  {
    routing::IndexRouter const router(type, false /* loadAltitudes */, [](std::string const &)
    { return std::string(); }, [](m2::PointD const &) { return std::string(); }, [](std::string const &)
    { return m2::RectD(); }, ids, std::make_shared<m4::Tree<routing::NumMwmId>>(), cache, dataSource);
    return static_cast<routing::IRouter const &>(router).IsTrafficSensitive();
  };
  TEST(isSensitive(routing::VehicleType::Car), ());
  for (auto const t : {routing::VehicleType::Pedestrian, routing::VehicleType::Bicycle, routing::VehicleType::Transit})
    TEST(!isSensitive(t), (t));
}
}  // namespace traffic_stash_creation_test
