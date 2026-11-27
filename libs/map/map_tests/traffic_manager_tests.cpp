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

// A file that says "no traffic" must remove the jams that were shown before it,
// and "not modified" must not: an empty answer is not the same as an unchanged one.
UNIT_TEST(TrafficManager_NewEmptyDataClearsTraffic)
{
  using Action = TrafficManager::ResponseAction;
  TEST_EQUAL(TrafficManager::ActionForResponse(true /* isNewData */, true /* hasTraffic */, true /* isLoaded */),
             Action::Update, ());
  TEST_EQUAL(TrafficManager::ActionForResponse(true, false, true), Action::Clear, ());
  TEST_EQUAL(TrafficManager::ActionForResponse(true, false, false), Action::Clear, ());
  TEST_EQUAL(TrafficManager::ActionForResponse(false, false, true), Action::Keep, ());
}

// "Not modified" for a region whose traffic is not there any more (it was switched off and on
// while the request was on its way) must not be taken for traffic.
UNIT_TEST(TrafficManager_NotModifiedWithoutDataIsRequestedAgain)
{
  using Action = TrafficManager::ResponseAction;
  TEST_EQUAL(TrafficManager::ActionForResponse(false /* isNewData */, false /* hasTraffic */, false /* isLoaded */),
             Action::RequestAgain, ());
}
}  // namespace traffic_manager_tests
