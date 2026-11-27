#include "testing/testing.hpp"

#include "routing/index_router.hpp"
#include "routing/traffic_stash.hpp"
#include "routing/vehicle_mask.hpp"

#include "routing_common/num_mwm_id.hpp"

#include "traffic/traffic_cache.hpp"

#include <memory>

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
}  // namespace traffic_stash_creation_test
