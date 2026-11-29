#pragma once

#include "traffic/incidents.hpp"
#include "traffic/traffic_info.hpp"

#include "drape_frontend/drape_engine_safe_ptr.hpp"
#include "drape_frontend/traffic_generator.hpp"

#include "drape/pointers.hpp"

#include "indexer/mwm_set.hpp"

#include "geometry/point2d.hpp"
#include "geometry/polyline2d.hpp"
#include "geometry/screenbase.hpp"

#include "base/thread.hpp"

#include <algorithm>
#include <atomic>
#include <chrono>
#include <condition_variable>
#include <cstdint>
#include <map>
#include <mutex>
#include <optional>
#include <set>
#include <string>
#include <utility>
#include <vector>

class TrafficManager final
{
public:
  enum class TrafficState
  {
    Disabled,
    Enabled,
    WaitingData,
    Outdated,
    NoData,
    NetworkError,
    ExpiredData,
    ExpiredApp
  };

  struct MyPosition
  {
    m2::PointD m_position = m2::PointD(0.0, 0.0);
    bool m_knownPosition = false;

    MyPosition() = default;
    MyPosition(m2::PointD const & position) : m_position(position), m_knownPosition(true) {}
  };

  using TrafficStateChangedFn = std::function<void(TrafficState)>;
  using EnabledChangedFn = std::function<void(bool enabled)>;
  using GetMwmsByRectFn = std::function<std::vector<MwmSet::MwmId>(m2::RectD const &)>;
  // The incidents of a region, all of them, each time they change; an empty vector when there are none any more.
  using IncidentsFn = std::function<void(MwmSet::MwmId const &, std::vector<traffic::Incident> const &)>;

  TrafficManager(GetMwmsByRectFn const & getMwmsByRectFn, size_t maxCacheSizeBytes,
                 traffic::TrafficObserver & observer);
  ~TrafficManager();

  void Teardown();

  TrafficState GetState() const;
  void SetStateListener(TrafficStateChangedFn const & onStateChangedFn);
  // Called synchronously by SetEnabled() when the layer is turned on or off.
  void SetEnabledListener(EnabledChangedFn const & onEnabledChangedFn);
  // Called on the thread of TrafficManager, which is not the GUI thread. The incidents of a region are
  // requested right after its traffic. They go when the layer is turned off or the region leaves the cache.
  // Calls come in order on that one thread: a non-empty call may still arrive just after SetEnabled(false)
  // returned, and the empty call of that region always follows it, so a listener only has to apply each call.
  void SetIncidentsListener(IncidentsFn const & onIncidentsFn);

  void SetDrapeEngine(ref_ptr<df::DrapeEngine> engine);
  void SetCurrentDataVersion(int64_t dataVersion);

  void SetEnabled(bool enabled);
  bool IsEnabled() const;

  // Returns true if traffic data should be requested in |state|.
  static bool ShouldRequestData(TrafficState state, bool isPaused);

  // Returns true if the traffic of a region that is shown and used for routing must be removed
  // after a failed request: |availability| is the result of the request and
  // |timeSinceLastResponse| is the age of the traffic.
  static bool ShouldDropData(traffic::TrafficInfo::Availability availability,
                             std::chrono::steady_clock::duration timeSinceLastResponse);

  // What to do with the answer to a traffic request that did not fail.
  enum class ResponseAction
  {
    // Show the traffic of the answer and use it for routing.
    Update,
    // The answer says that there is no traffic, or the traffic it has is too old: remove what was shown before.
    Clear,
    // The traffic has not changed since the last answer.
    Keep,
    // "Not changed", but the traffic it refers to is not there any more: ask for the data itself.
    RequestAgain
  };
  // |isOutdated| is about the traffic of the answer if |isNewData|, and about the traffic in use otherwise.
  static ResponseAction ActionForResponse(bool isNewData, bool hasTraffic, bool isLoaded, bool isOutdated);
  // Returns true if |action| changes the traffic that is shown and used for routing: |hadTraffic| says
  // whether there was any, and |isSameTraffic| whether the traffic of the answer is the same as it.
  // A server writes its files again every few minutes although nothing has changed.
  static bool ChangesTraffic(ResponseAction action, bool hadTraffic, bool isSameTraffic);

  // The incidents of a region as they were handed on, and what is needed to apply the next answer.
  struct IncidentsEntry
  {
    // An answer is in use, so that "not modified" refers to it.
    bool m_isLoaded = false;
    // When the incidents in use were made, in seconds since the epoch; zero if they are not dated or there are none.
    uint64_t m_timestamp = 0;
    std::vector<traffic::Incident> m_items;
    std::chrono::steady_clock::time_point m_lastResponseTime;
  };

  struct IncidentsChange
  {
    // The incidents to hand on if they are not the ones that were handed on before.
    std::optional<std::vector<traffic::Incident>> m_handOn;
    // The next request must be without the ETag, so that it brings the file itself.
    bool m_forgetETag = false;
  };

  // The rules of the traffic file (ActionForResponse(), ChangesTraffic(), ShouldDropData()) applied to the
  // incidents of a region in |entry|: after an answer (|now| is the time of the server in seconds since the
  // epoch, |steadyNow| that of the device) and after a request without a usable answer.
  static IncidentsChange ApplyIncidentsResponse(IncidentsEntry & entry, traffic::IncidentsResponse && response,
                                                uint64_t now, std::chrono::steady_clock::time_point steadyNow);
  static IncidentsChange ApplyIncidentsFailure(IncidentsEntry & entry, traffic::TrafficInfo::Availability availability,
                                               std::chrono::steady_clock::time_point steadyNow);

  void UpdateViewport(ScreenBase const & screen);
  void UpdateMyPosition(MyPosition const & myPosition);

  void Invalidate();

  void OnDestroySurface();
  void OnRecoverSurface();

  void OnMwmDeregistered(platform::LocalCountryFile const & countryFile);
  void Clear();

  void OnEnterForeground();
  void OnEnterBackground();

  void SetSimplifiedColorScheme(bool simplified);
  bool HasSimplifiedColorScheme() const { return m_hasSimplifiedColorScheme; }

private:
  struct CacheEntry
  {
    CacheEntry();
    explicit CacheEntry(std::chrono::time_point<std::chrono::steady_clock> const & requestTime);

    bool m_isLoaded;
    size_t m_dataSize;
    // When the traffic in use was made, in seconds since the epoch; zero if it is not dated or there is none.
    uint64_t m_dataTimestamp = 0;
    // TrafficInfo::GetContentHash() of the traffic in use.
    uint64_t m_dataHash = 0;

    std::chrono::time_point<std::chrono::steady_clock> m_lastActiveTime;
    std::chrono::time_point<std::chrono::steady_clock> m_lastRequestTime;
    std::chrono::time_point<std::chrono::steady_clock> m_lastResponseTime;

    // The number of the requests in a row that failed without an answer from the server.
    int m_failedRequestsCount;
    bool m_isWaitingForResponse;

    traffic::TrafficInfo::Availability m_lastAvailability;

    IncidentsEntry m_incidents;
  };

  void ThreadRoutine();
  bool WaitForRequest(std::vector<MwmSet::MwmId> & mwms);

  void OnTrafficDataResponse(traffic::TrafficInfo && info);
  void OnTrafficRequestFailed(traffic::TrafficInfo && info);

  // Requests the incidents of |mwmId| after its traffic, whose availability is |trafficAvailability|: without
  // an answer to the traffic request they are not requested and count as unanswered as well.
  void RequestIncidents(MwmSet::MwmId const & mwmId, traffic::TrafficInfo::Availability trafficAvailability);

  // What the incidents listener is to be told, in this order.
  using IncidentsCalls = std::vector<std::pair<MwmSet::MwmId, std::vector<traffic::Incident>>>;
  // Needs |m_mutex|: the regions that lost their incidents, then |handOn| for |mwmId| if it has a value. Taken
  // in the same lock as |handOn| is made, so that a region is never told of incidents it has already lost.
  IncidentsCalls TakeIncidentsCalls(MwmSet::MwmId const & mwmId,
                                    std::optional<std::vector<traffic::Incident>> && handOn);
  // On the thread of TrafficManager, without |m_mutex|.
  void CallIncidentsListener(IncidentsCalls const & calls);
  // Needs |m_mutex|: notes that |mwmId| is losing its incidents, so that the listener gets an empty vector for it.
  void ForgetIncidents(MwmSet::MwmId const & mwmId, CacheEntry const & entry);

  /// \brief Updates |activeMwms| and request traffic data.
  /// \param rect is a rectangle covering a new active mwm set.
  /// \note |lastMwmsByRect|/|activeMwms| may be either |m_lastDrapeMwmsByRect/|m_activeDrapeMwms|
  /// or |m_lastRoutingMwmsByRect|/|m_activeRoutingMwms|.
  /// \note |m_mutex| is locked inside the method. So the method should be called without |m_mutex|.
  void UpdateActiveMwms(m2::RectD const & rect, std::vector<MwmSet::MwmId> & lastMwmsByRect,
                        std::set<MwmSet::MwmId> & activeMwms);

  // This is a group of methods that haven't their own synchronization inside.
  void RequestTrafficData();
  void RequestTrafficData(MwmSet::MwmId const & mwmId, bool force);

  void ClearImpl();
  void ClearCache(MwmSet::MwmId const & mwmId);
  void ShrinkCacheToAllowableSize();

  void UpdateState();
  void ChangeState(TrafficState newState);

  void UniteActiveMwms(std::set<MwmSet::MwmId> & activeMwms) const;

  void Pause();
  void Resume();

  template <class F>
  void ForEachActiveMwm(F && f) const
  {
    std::set<MwmSet::MwmId> activeMwms;
    UniteActiveMwms(activeMwms);
    std::for_each(activeMwms.begin(), activeMwms.end(), std::forward<F>(f));
  }

  GetMwmsByRectFn m_getMwmsByRectFn;
  traffic::TrafficObserver & m_observer;

  df::DrapeEngineSafePtr m_drapeEngine;
  std::atomic<int64_t> m_currentDataVersion;

  // These fields have a flag of their initialization.
  std::pair<MyPosition, bool> m_currentPosition = {MyPosition(), false};
  std::pair<ScreenBase, bool> m_currentModelView = {ScreenBase(), false};

  std::atomic<TrafficState> m_state;
  TrafficStateChangedFn m_onStateChangedFn;
  EnabledChangedFn m_onEnabledChangedFn;
  IncidentsFn m_onIncidentsFn;

  bool m_hasSimplifiedColorScheme = true;

  size_t m_maxCacheSizeBytes;
  size_t m_currentCacheSizeBytes = 0;

  std::map<MwmSet::MwmId, CacheEntry> m_mwmCache;

  bool m_isRunning;
  std::condition_variable m_condition;

  std::vector<MwmSet::MwmId> m_lastDrapeMwmsByRect;
  std::set<MwmSet::MwmId> m_activeDrapeMwms;
  std::vector<MwmSet::MwmId> m_lastRoutingMwmsByRect;
  std::set<MwmSet::MwmId> m_activeRoutingMwms;

  // The ETag or entity tag is part of HTTP, the protocol for the World Wide Web.
  // It is one of several mechanisms that HTTP provides for web cache validation,
  // which allows a client to make conditional requests.
  std::map<MwmSet::MwmId, std::string> m_trafficETags;
  std::map<MwmSet::MwmId, std::string> m_incidentsETags;
  // The regions that had incidents and lost them with the cache: the listener is told on the thread.
  std::vector<MwmSet::MwmId> m_incidentsToClear;

  std::atomic<bool> m_isPaused;

  std::vector<MwmSet::MwmId> m_requestedMwms;
  std::mutex m_mutex;
  threads::SimpleThread m_thread;
};

extern std::string DebugPrint(TrafficManager::TrafficState state);
std::string DebugPrint(TrafficManager::ResponseAction action);
