#include "testing/testing.hpp"

#include "map/framework.hpp"
#include "map/traffic_manager.hpp"

#include "platform/settings.hpp"

#include <chrono>
#include <optional>
#include <string>
#include <string_view>
#include <vector>

namespace traffic_manager_tests
{
using State = TrafficManager::TrafficState;

// Turning traffic off turns sharing off. A build without crowd reports has no sharing and writes no such setting.
UNIT_TEST(TrafficManager_TrafficOffAndSharingSetting)
{
  std::string_view constexpr kKeys[] = {"TrafficEnabled", "TrafficShareSpeeds"};
  std::vector<std::optional<std::string>> saved;
  for (auto const key : kKeys)
  {
    std::string value;
    saved.push_back(settings::Get(key, value) ? std::optional(value) : std::nullopt);
  }

  settings::Delete(kKeys[1]);
  Framework::SaveTrafficEnabled(false);
  bool sharing = true;
  bool const isWritten = settings::Get(kKeys[1], sharing);
#ifdef TRAFFIC_CROWD_REPORTS
  TEST(isWritten && !sharing, ());
#else
  TEST(!isWritten, (sharing));
#endif

  for (size_t i = 0; i < saved.size(); ++i)
    if (saved[i])
      settings::Set(kKeys[i], *saved[i]);
    else
      settings::Delete(kKeys[i]);
}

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
  TEST_EQUAL(TrafficManager::ActionForResponse(true /* isNewData */, true /* hasTraffic */, true /* isLoaded */,
                                               false /* isOutdated */),
             Action::Update, ());
  TEST_EQUAL(TrafficManager::ActionForResponse(true, false, true, false), Action::Clear, ());
  TEST_EQUAL(TrafficManager::ActionForResponse(true, false, false, false), Action::Clear, ());
  TEST_EQUAL(TrafficManager::ActionForResponse(false, false, true, false), Action::Keep, ());
}

// "Not modified" for a region whose traffic is not there any more (it was switched off and on
// while the request was on its way) must not be taken for traffic.
UNIT_TEST(TrafficManager_NotModifiedWithoutDataIsRequestedAgain)
{
  using Action = TrafficManager::ResponseAction;
  TEST_EQUAL(TrafficManager::ActionForResponse(false /* isNewData */, false /* hasTraffic */, false /* isLoaded */,
                                               false /* isOutdated */),
             Action::RequestAgain, ());
  TEST_EQUAL(TrafficManager::ActionForResponse(false, false, false, true), Action::RequestAgain, ());
}

// A server that still answers but has stopped making traffic files: what it has is old, and old
// traffic is removed whether it comes as a file or as "not modified".
UNIT_TEST(TrafficManager_OutdatedDataClearsTraffic)
{
  using Action = TrafficManager::ResponseAction;
  TEST_EQUAL(TrafficManager::ActionForResponse(true /* isNewData */, true /* hasTraffic */, true /* isLoaded */,
                                               true /* isOutdated */),
             Action::Clear, ());
  TEST_EQUAL(TrafficManager::ActionForResponse(true, true, false, true), Action::Clear, ());
  TEST_EQUAL(TrafficManager::ActionForResponse(false, false, true, true), Action::Clear, ());
}

// A server writes its files again every few minutes so that they say they are fresh. The same
// traffic again must not draw the roads or build the route again, and neither must "no traffic"
// where there was none.
UNIT_TEST(TrafficManager_SameTrafficAgainChangesNothing)
{
  using Action = TrafficManager::ResponseAction;
  TEST(TrafficManager::ChangesTraffic(Action::Update, false /* hadTraffic */, false /* isSameTraffic */), ());
  TEST(TrafficManager::ChangesTraffic(Action::Update, true, false), ());
  TEST(!TrafficManager::ChangesTraffic(Action::Update, true, true), ());
  // Nothing was there: what the hash of nothing was does not matter.
  TEST(TrafficManager::ChangesTraffic(Action::Update, false, true), ());

  TEST(TrafficManager::ChangesTraffic(Action::Clear, true, false), ());
  TEST(!TrafficManager::ChangesTraffic(Action::Clear, false, false), ());

  TEST(!TrafficManager::ChangesTraffic(Action::Keep, true, true), ());
  TEST(!TrafficManager::ChangesTraffic(Action::RequestAgain, false, false), ());
}
}  // namespace traffic_manager_tests
