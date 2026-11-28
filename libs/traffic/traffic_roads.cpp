#include "traffic/traffic_roads.hpp"

#include "routing_common/car_model.hpp"

#include "indexer/ftypes_matcher.hpp"

namespace traffic
{
bool IsTrafficRoad(feature::TypesHolder const & types)
{
  if (!routing::CarModel::AllLimitsInstance().IsRoad(types))
    return false;

  switch (ftypes::GetHighwayClass(types))
  {
  case ftypes::HighwayClass::Trunk:
  case ftypes::HighwayClass::Primary:
  case ftypes::HighwayClass::Secondary: return true;
  default: return false;
  }
}
}  // namespace traffic
