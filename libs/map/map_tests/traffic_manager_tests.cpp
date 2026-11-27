#include "testing/testing.hpp"

#include "map/traffic_manager.hpp"

namespace traffic_manager_tests
{
using State = TrafficManager::TrafficState;

// A failed request must not stop the updates: the server or the network may come back.
UNIT_TEST(TrafficManager_KeepsRequestingAfterNetworkError)
{
  TEST(TrafficManager::ShouldRequestData(State::NetworkError, false /* isPaused */), ());
  for (auto const state :
       {State::Enabled, State::WaitingData, State::Outdated, State::NoData, State::ExpiredData, State::ExpiredApp})
    TEST(TrafficManager::ShouldRequestData(state, false /* isPaused */), (state));
}

UNIT_TEST(TrafficManager_NoRequestsWhenDisabledOrPaused)
{
  TEST(!TrafficManager::ShouldRequestData(State::Disabled, false /* isPaused */), ());
  TEST(!TrafficManager::ShouldRequestData(State::Enabled, true /* isPaused */), ());
  TEST(!TrafficManager::ShouldRequestData(State::NetworkError, true /* isPaused */), ());
}
}  // namespace traffic_manager_tests
