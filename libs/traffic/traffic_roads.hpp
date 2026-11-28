#pragma once

#include "indexer/feature_data.hpp"

namespace traffic
{
// The roads traffic is matched and reported for: trunk, primary, secondary, links included.
bool IsTrafficRoad(feature::TypesHolder const & types);
}  // namespace traffic
