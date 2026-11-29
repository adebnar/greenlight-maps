#include "testing/testing.hpp"

#include "map/framework.hpp"
#include "map/traffic_manager.hpp"

#include "traffic/incidents.hpp"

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
namespace
{
using Clock = std::chrono::steady_clock;
using A = traffic::TrafficInfo::Availability;
uint64_t constexpr kNow = 1795825650;

std::vector<traffic::Incident> SomeIncidents(std::string const & detail = "Debris")
{
  traffic::Incident incident;
  incident.m_kind = traffic::IncidentKind::Hazard;
  incident.m_position = ms::LatLon(44.9, -93.25);
  incident.m_detail = detail;
  return {incident};
}

traffic::IncidentsResponse File(std::vector<traffic::Incident> const & items, uint64_t madeAt = kNow - 60)
{
  traffic::IncidentsResponse response;
  response.m_availability = A::IsAvailable;
  response.m_isNewData = true;
  response.m_incidents = {madeAt, items};
  response.m_serverTime = kNow;
  return response;
}

traffic::IncidentsResponse NotModified()
{
  traffic::IncidentsResponse response;
  response.m_availability = A::IsAvailable;
  response.m_serverTime = kNow;
  return response;
}
}  // namespace

// Incidents are handed on when they change, and only then: a server writes its files again every few minutes.
UNIT_TEST(TrafficManager_IncidentsAreHandedOnOncePerChange)
{
  TrafficManager::IncidentsEntry entry;
  auto const t = Clock::now();
  auto change = TrafficManager::ApplyIncidentsResponse(entry, File(SomeIncidents()), kNow, t);
  TEST(change.m_handOn, ());
  TEST_EQUAL(*change.m_handOn, SomeIncidents(), ());
  TEST(!change.m_forgetETag, ());

  TEST(!TrafficManager::ApplyIncidentsResponse(entry, File(SomeIncidents(), kNow - 30), kNow, t).m_handOn, ());
  TEST(!TrafficManager::ApplyIncidentsResponse(entry, NotModified(), kNow, t).m_handOn, ());

  change = TrafficManager::ApplyIncidentsResponse(entry, File(SomeIncidents("Gravel")), kNow, t);
  TEST(change.m_handOn, ());
  TEST_EQUAL(*change.m_handOn, SomeIncidents("Gravel"), ());
}

// A file without incidents removes those handed on before; none where there were none is not handed on.
UNIT_TEST(TrafficManager_EmptyIncidentsFileClearsThem)
{
  TrafficManager::IncidentsEntry entry;
  auto const t = Clock::now();
  TEST(!TrafficManager::ApplyIncidentsResponse(entry, File({}), kNow, t).m_handOn, ());
  TrafficManager::ApplyIncidentsResponse(entry, File(SomeIncidents()), kNow, t);
  auto const change = TrafficManager::ApplyIncidentsResponse(entry, File({}), kNow, t);
  TEST(change.m_handOn && change.m_handOn->empty(), ());
  TEST(entry.m_items.empty(), ());
}

// Older than 15 minutes by the clock of the server is no incidents, as a file or as "not modified".
UNIT_TEST(TrafficManager_OutdatedIncidentsAreCleared)
{
  auto const t = Clock::now();
  {
    TrafficManager::IncidentsEntry entry;
    TrafficManager::ApplyIncidentsResponse(entry, File(SomeIncidents()), kNow, t);
    auto const change = TrafficManager::ApplyIncidentsResponse(entry, File(SomeIncidents(), kNow - 16 * 60), kNow, t);
    TEST(change.m_handOn && change.m_handOn->empty(), ());
  }
  {
    TrafficManager::IncidentsEntry entry;
    TrafficManager::ApplyIncidentsResponse(entry, File(SomeIncidents(), kNow - 14 * 60), kNow, t);
    TEST(!TrafficManager::ApplyIncidentsResponse(entry, NotModified(), kNow, t).m_handOn, ());
    auto const change = TrafficManager::ApplyIncidentsResponse(entry, NotModified(), kNow + 2 * 60, t);
    TEST(change.m_handOn && change.m_handOn->empty(), ());
    // What is gone stays gone: "not modified" after it changes nothing again.
    TEST(!TrafficManager::ApplyIncidentsResponse(entry, NotModified(), kNow + 3 * 60, t).m_handOn, ());
  }
  {
    // A file that is not dated is never too old.
    TrafficManager::IncidentsEntry entry;
    TEST(TrafficManager::ApplyIncidentsResponse(entry, File(SomeIncidents(), 0), kNow, t).m_handOn, ());
  }
}

// "Not modified" when nothing was read before (the layer went off and on meanwhile) asks for the file again.
UNIT_TEST(TrafficManager_IncidentsNotModifiedWithoutAFileAreRequestedAgain)
{
  TrafficManager::IncidentsEntry entry;
  auto const change = TrafficManager::ApplyIncidentsResponse(entry, NotModified(), kNow, Clock::now());
  TEST(!change.m_handOn, ());
  TEST(change.m_forgetETag, ());
  TEST(!entry.m_isLoaded, ());
}

// A 404 is no incidents; without an answer the last ones are kept for six minutes.
UNIT_TEST(TrafficManager_IncidentsAfterFailedRequests)
{
  using std::chrono::minutes;
  auto const t = Clock::now();
  {
    TrafficManager::IncidentsEntry entry;
    TrafficManager::ApplyIncidentsResponse(entry, File(SomeIncidents()), kNow, t);
    TEST(!TrafficManager::ApplyIncidentsFailure(entry, A::Unknown, t + minutes(5)).m_handOn, ());
    TEST_EQUAL(entry.m_items, SomeIncidents(), ());
    auto const change = TrafficManager::ApplyIncidentsFailure(entry, A::Unknown, t + minutes(6));
    TEST(change.m_handOn && change.m_handOn->empty(), ());
    TEST(change.m_forgetETag, ());
    TEST(!TrafficManager::ApplyIncidentsFailure(entry, A::Unknown, t + minutes(7)).m_handOn, ());
  }
  for (auto const a : {A::NoData, A::ExpiredData, A::ExpiredApp})
  {
    TrafficManager::IncidentsEntry entry;
    TrafficManager::ApplyIncidentsResponse(entry, File(SomeIncidents()), kNow, t);
    auto const change = TrafficManager::ApplyIncidentsFailure(entry, a, t);
    TEST(change.m_handOn && change.m_handOn->empty(), (a));
    TEST(!entry.m_isLoaded, (a));
  }
  {
    // Nothing to remove where there was nothing.
    TrafficManager::IncidentsEntry entry;
    TEST(!TrafficManager::ApplyIncidentsFailure(entry, A::NoData, t).m_handOn, ());
  }
}
}  // namespace traffic_manager_tests
