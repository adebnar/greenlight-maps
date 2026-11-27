#include "testing/testing.hpp"

#include "map/traffic_manager.hpp"

#include <chrono>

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

// Traffic that the server does not confirm any more must leave the map and the routes.
UNIT_TEST(TrafficManager_DropsDataTheServerNoLongerHas)
{
  using A = traffic::TrafficInfo::Availability;
  using std::chrono::minutes;
  for (auto const a : {A::NoData, A::ExpiredData, A::ExpiredApp})
    TEST(TrafficManager::ShouldDropData(a, minutes(0)), (a));
  TEST(!TrafficManager::ShouldDropData(A::IsAvailable, minutes(60)), ());
}

// A short loss of the network keeps the last known traffic, a long one does not.
UNIT_TEST(TrafficManager_DropsDataAfterLongNetworkLoss)
{
  using A = traffic::TrafficInfo::Availability;
  using std::chrono::minutes;
  TEST(!TrafficManager::ShouldDropData(A::Unknown, minutes(1)), ());
  TEST(!TrafficManager::ShouldDropData(A::Unknown, minutes(5)), ());
  TEST(TrafficManager::ShouldDropData(A::Unknown, minutes(6)), ());
  TEST(TrafficManager::ShouldDropData(A::Unknown, minutes(30)), ());
}
}  // namespace traffic_manager_tests
