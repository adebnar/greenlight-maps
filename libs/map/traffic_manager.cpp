#include "map/traffic_manager.hpp"

#include "drape_frontend/drape_engine.hpp"
#include "drape_frontend/visual_params.hpp"

#include "geometry/mercator.hpp"

#include "platform/platform.hpp"

using namespace std::chrono;

namespace
{
auto constexpr kUpdateInterval = minutes(1);
auto constexpr kOutdatedDataTimeout = minutes(5) + kUpdateInterval;
auto constexpr kNetworkErrorTimeout = minutes(20);
}  // namespace

TrafficManager::CacheEntry::CacheEntry()
  : m_isLoaded(false)
  , m_dataSize(0)
  , m_failedRequestsCount(0)
  , m_isWaitingForResponse(false)
  , m_lastAvailability(traffic::TrafficInfo::Availability::Unknown)
{}

TrafficManager::CacheEntry::CacheEntry(time_point<steady_clock> const & requestTime)
  : m_isLoaded(false)
  , m_dataSize(0)
  , m_lastActiveTime(requestTime)
  , m_lastRequestTime(requestTime)
  , m_failedRequestsCount(0)
  , m_isWaitingForResponse(true)
  , m_lastAvailability(traffic::TrafficInfo::Availability::Unknown)
{}

TrafficManager::TrafficManager(GetMwmsByRectFn const & getMwmsByRectFn, size_t maxCacheSizeBytes,
                               traffic::TrafficObserver & observer)
  : m_getMwmsByRectFn(getMwmsByRectFn)
  , m_observer(observer)
  , m_currentDataVersion(0)
  , m_state(TrafficState::Disabled)
  , m_maxCacheSizeBytes(maxCacheSizeBytes)
  , m_isRunning(true)
  , m_isPaused(false)
  , m_thread(&TrafficManager::ThreadRoutine, this)
{
  CHECK(m_getMwmsByRectFn != nullptr, ());
}

TrafficManager::~TrafficManager()
{
#ifdef DEBUG
  {
    std::lock_guard<std::mutex> lock(m_mutex);
    ASSERT(!m_isRunning, ());
  }
#endif
}

void TrafficManager::Teardown()
{
  {
    std::lock_guard<std::mutex> lock(m_mutex);
    if (!m_isRunning)
      return;
    m_isRunning = false;
  }
  m_condition.notify_one();
  m_thread.join();
}

TrafficManager::TrafficState TrafficManager::GetState() const
{
  return m_state;
}

void TrafficManager::SetStateListener(TrafficStateChangedFn const & onStateChangedFn)
{
  m_onStateChangedFn = onStateChangedFn;
}

void TrafficManager::SetEnabledListener(EnabledChangedFn const & onEnabledChangedFn)
{
  m_onEnabledChangedFn = onEnabledChangedFn;
}

void TrafficManager::SetEnabled(bool enabled)
{
  {
    std::lock_guard<std::mutex> lock(m_mutex);
    if (enabled == IsEnabled())
      return;
    ClearImpl();
    ChangeState(enabled ? TrafficState::Enabled : TrafficState::Disabled);
  }

  m_drapeEngine.SafeCall(&df::DrapeEngine::EnableTraffic, enabled);

  if (enabled)
    Invalidate();
  else
    m_observer.OnTrafficInfoClear();

  if (m_onEnabledChangedFn)
    m_onEnabledChangedFn(enabled);
}

void TrafficManager::Clear()
{
  std::lock_guard<std::mutex> lock(m_mutex);
  ClearImpl();

  // Not sure, but looks like Drape notification is not needed, see df::TrafficRenderer.
}

void TrafficManager::ClearImpl()
{
  m_currentCacheSizeBytes = 0;
  m_mwmCache.clear();
  m_lastDrapeMwmsByRect.clear();
  m_lastRoutingMwmsByRect.clear();
  m_activeDrapeMwms.clear();
  m_activeRoutingMwms.clear();
  m_requestedMwms.clear();
  m_trafficETags.clear();
}

void TrafficManager::SetDrapeEngine(ref_ptr<df::DrapeEngine> engine)
{
  m_drapeEngine.Set(engine);
}

void TrafficManager::SetCurrentDataVersion(int64_t dataVersion)
{
  m_currentDataVersion = dataVersion;
}

void TrafficManager::OnMwmDeregistered(platform::LocalCountryFile const & countryFile)
{
  if (!IsEnabled())
    return;

  {
    std::lock_guard<std::mutex> lock(m_mutex);

    MwmSet::MwmId mwmId;
    for (auto const & cacheEntry : m_mwmCache)
    {
      if (cacheEntry.first.IsDeregistered(countryFile))
      {
        mwmId = cacheEntry.first;
        break;
      }
    }

    ClearCache(mwmId);
  }
}

void TrafficManager::OnDestroySurface()
{
  Pause();
}

void TrafficManager::OnRecoverSurface()
{
  Resume();
}

void TrafficManager::Invalidate()
{
  if (!IsEnabled())
    return;

  m_lastDrapeMwmsByRect.clear();
  m_lastRoutingMwmsByRect.clear();

  if (m_currentModelView.second)
    UpdateViewport(m_currentModelView.first);
  if (m_currentPosition.second)
    UpdateMyPosition(m_currentPosition.first);
}

void TrafficManager::UpdateActiveMwms(m2::RectD const & rect, std::vector<MwmSet::MwmId> & lastMwmsByRect,
                                      std::set<MwmSet::MwmId> & activeMwms)
{
  auto mwms = m_getMwmsByRectFn(rect);
  if (lastMwmsByRect == mwms)
    return;
  lastMwmsByRect = mwms;

  {
    std::lock_guard<std::mutex> lock(m_mutex);
    activeMwms.clear();
    for (auto const & mwm : mwms)
      if (mwm.IsAlive())
        activeMwms.insert(mwm);
    RequestTrafficData();
  }
}

void TrafficManager::UpdateMyPosition(MyPosition const & myPosition)
{
  // Side of square around |myPosition|. Every mwm which is covered by the square
  // will get traffic info.
  double const kSquareSideM = 5000.0;
  m_currentPosition = {myPosition, true /* initialized */};

  if (!ShouldRequestData(m_state, m_isPaused))
    return;

  m2::RectD const rect = mercator::RectByCenterXYAndSizeInMeters(myPosition.m_position, kSquareSideM / 2.0);
  // Request traffic.
  UpdateActiveMwms(rect, m_lastRoutingMwmsByRect, m_activeRoutingMwms);

  // @TODO Do all routing stuff.
}

void TrafficManager::UpdateViewport(ScreenBase const & screen)
{
  m_currentModelView = {screen, true /* initialized */};

  if (!ShouldRequestData(m_state, m_isPaused))
    return;

  if (df::GetZoomLevel(screen.GetScale()) < df::kRoadClass0ZoomLevel)
    return;

  // Request traffic.
  UpdateActiveMwms(screen.ClipRect(), m_lastDrapeMwmsByRect, m_activeDrapeMwms);
}

void TrafficManager::ThreadRoutine()
{
  std::vector<MwmSet::MwmId> mwms;
  while (WaitForRequest(mwms))
  {
    for (auto const & mwm : mwms)
    {
      if (!mwm.IsAlive())
        continue;

      traffic::TrafficInfo info(mwm, m_currentDataVersion);

      std::string tag;
      {
        std::lock_guard<std::mutex> lock(m_mutex);
        tag = m_trafficETags[mwm];
      }

      if (info.ReceiveTrafficData(tag))
      {
        {
          // The tag is kept only for the data that is in use: not after a failure
          // and not if the traffic was switched off or the region was dropped meanwhile.
          std::lock_guard<std::mutex> lock(m_mutex);
          if (m_mwmCache.find(mwm) != m_mwmCache.end())
            m_trafficETags[mwm] = tag;
        }
        OnTrafficDataResponse(std::move(info));
      }
      else
      {
        LOG(LWARNING, ("Traffic request failed. Mwm =", mwm));
        OnTrafficRequestFailed(std::move(info));
      }
    }
    mwms.clear();
  }
}

bool TrafficManager::WaitForRequest(std::vector<MwmSet::MwmId> & mwms)
{
  std::unique_lock<std::mutex> lock(m_mutex);

  bool const timeout =
      !m_condition.wait_for(lock, kUpdateInterval, [this] { return !m_isRunning || !m_requestedMwms.empty(); });

  if (!m_isRunning)
    return false;

  if (timeout)
    RequestTrafficData();

  if (!m_requestedMwms.empty())
    mwms.swap(m_requestedMwms);

  return true;
}

void TrafficManager::RequestTrafficData(MwmSet::MwmId const & mwmId, bool force)
{
  bool needRequesting = false;
  auto const currentTime = steady_clock::now();
  auto const it = m_mwmCache.find(mwmId);
  if (it == m_mwmCache.end())
  {
    needRequesting = true;
    m_mwmCache.insert(std::make_pair(mwmId, CacheEntry(currentTime)));
  }
  else
  {
    auto const passedSeconds = currentTime - it->second.m_lastRequestTime;
    if (passedSeconds >= kUpdateInterval || force)
    {
      needRequesting = true;
      it->second.m_isWaitingForResponse = true;
      it->second.m_lastRequestTime = currentTime;
    }
    if (!force)
      it->second.m_lastActiveTime = currentTime;
  }

  if (needRequesting)
  {
    m_requestedMwms.push_back(mwmId);
    m_condition.notify_one();
  }
}

void TrafficManager::RequestTrafficData()
{
  if ((m_activeDrapeMwms.empty() && m_activeRoutingMwms.empty()) || !ShouldRequestData(m_state, m_isPaused))
    return;

  ForEachActiveMwm([this](MwmSet::MwmId const & mwmId)
  {
    ASSERT(mwmId.IsAlive(), ());
    RequestTrafficData(mwmId, false /* force */);
  });
  UpdateState();
}

void TrafficManager::OnTrafficRequestFailed(traffic::TrafficInfo && info)
{
  std::lock_guard<std::mutex> lock(m_mutex);

  auto it = m_mwmCache.find(info.GetMwmId());
  if (it == m_mwmCache.end())
    return;

  it->second.m_isWaitingForResponse = false;
  it->second.m_lastAvailability = info.GetAvailability();

  // The request is repeated with the next regular update, so that a server or a network
  // that is down is asked once per update interval and is noticed when it is back.
  if (info.GetAvailability() == traffic::TrafficInfo::Availability::Unknown)
    ++it->second.m_failedRequestsCount;

  if (it->second.m_isLoaded &&
      ShouldDropData(info.GetAvailability(), steady_clock::now() - it->second.m_lastResponseTime))
  {
    LOG(LINFO, ("Removing the traffic of", info.GetMwmId(), "after", info.GetAvailability()));
    ASSERT_GREATER_OR_EQUAL(m_currentCacheSizeBytes, it->second.m_dataSize, ());
    m_currentCacheSizeBytes -= it->second.m_dataSize;
    it->second.m_dataSize = 0;
    it->second.m_isLoaded = false;
    it->second.m_dataTimestamp = 0;
    // The next answer must carry the data even if it is the one that was shown before.
    m_trafficETags.erase(info.GetMwmId());

    m_drapeEngine.SafeCall(&df::DrapeEngine::ClearTrafficCache, info.GetMwmId());
    GetPlatform().RunTask(Platform::Thread::Gui,
                          [this, mwmId = info.GetMwmId()]() { m_observer.OnTrafficInfoRemoved(mwmId); });
  }

  UpdateState();
}

// static
TrafficManager::ResponseAction TrafficManager::ActionForResponse(bool isNewData, bool hasTraffic, bool isLoaded,
                                                                 bool isOutdated)
{
  if (!isNewData)
  {
    if (!isLoaded)
      return ResponseAction::RequestAgain;
    return isOutdated ? ResponseAction::Clear : ResponseAction::Keep;
  }
  return hasTraffic && !isOutdated ? ResponseAction::Update : ResponseAction::Clear;
}

// static
bool TrafficManager::ChangesTraffic(ResponseAction action, bool hadTraffic, bool isSameTraffic)
{
  switch (action)
  {
  case ResponseAction::Update: return !hadTraffic || !isSameTraffic;
  case ResponseAction::Clear: return hadTraffic;
  case ResponseAction::Keep:
  case ResponseAction::RequestAgain: return false;
  }
  return false;
}

void TrafficManager::OnTrafficDataResponse(traffic::TrafficInfo && info)
{
  ResponseAction action;
  bool changesTraffic = false;
  {
    std::lock_guard<std::mutex> lock(m_mutex);

    auto it = m_mwmCache.find(info.GetMwmId());
    if (it == m_mwmCache.end())
      return;

    // The server answers but the traffic it has may be old: a publisher that stopped leaves its last files behind.
    // By the clock of the server if it says the time, so that a device with a wrong clock sees the same traffic.
    auto const now = info.GetServerTime() != 0
                         ? info.GetServerTime()
                         : static_cast<uint64_t>(duration_cast<seconds>(system_clock::now().time_since_epoch()).count());
    auto const timestamp = info.IsNewData() ? info.GetTimestamp() : it->second.m_dataTimestamp;
    bool const isOutdated = traffic::TrafficInfo::IsOutdated(timestamp, now);
    action = ActionForResponse(info.IsNewData(), !info.GetColoring().empty(), it->second.m_isLoaded, isOutdated);
    if (isOutdated)
      LOG(LINFO, ("The traffic of", info.GetMwmId(), "is", now - timestamp, "seconds old and is not used."));

    it->second.m_isWaitingForResponse = false;
    it->second.m_failedRequestsCount = 0;
    it->second.m_lastAvailability = info.GetAvailability();

    if (action == ResponseAction::RequestAgain)
    {
      // Without the tag the next regular request gets the data.
      m_trafficETags.erase(info.GetMwmId());
    }
    else
    {
      it->second.m_isLoaded = true;
      it->second.m_lastResponseTime = steady_clock::now();
    }

    if (action == ResponseAction::Update || action == ResponseAction::Clear)
    {
      // Update cache.
      size_t constexpr kElementSize = sizeof(traffic::TrafficInfo::RoadSegmentId) + sizeof(traffic::SpeedGroup);
      // Nothing is kept of traffic that is not used. Its timestamp is dropped with it, so that
      // "not modified" after it does not remove the traffic, and rebuild the route, again and again.
      size_t const dataSize = action == ResponseAction::Update ? info.GetColoring().size() * kElementSize : 0;
      uint64_t const dataHash = action == ResponseAction::Update ? info.GetContentHash() : 0;
      changesTraffic = ChangesTraffic(action, it->second.m_dataSize != 0, dataHash == it->second.m_dataHash);
      it->second.m_dataHash = dataHash;
      it->second.m_dataTimestamp = action == ResponseAction::Update ? info.GetTimestamp() : 0;
      ASSERT_GREATER_OR_EQUAL(m_currentCacheSizeBytes, it->second.m_dataSize, ());
      m_currentCacheSizeBytes = m_currentCacheSizeBytes - it->second.m_dataSize + dataSize;
      it->second.m_dataSize = dataSize;
      ShrinkCacheToAllowableSize();
    }

    UpdateState();
  }

  // The same traffic again, or none where there was none: the roads and the route stay as they are.
  if (!changesTraffic)
    return;

  if (action == ResponseAction::Update)
  {
    m_drapeEngine.SafeCall(&df::DrapeEngine::UpdateTraffic, static_cast<traffic::TrafficInfo const &>(info));

    // Update traffic colors for routing.
    m_observer.OnTrafficInfoAdded(std::move(info));
  }
  else if (action == ResponseAction::Clear)
  {
    m_drapeEngine.SafeCall(&df::DrapeEngine::ClearTrafficCache, info.GetMwmId());
    GetPlatform().RunTask(Platform::Thread::Gui,
                          [this, mwmId = info.GetMwmId()]() { m_observer.OnTrafficInfoRemoved(mwmId); });
  }
}

void TrafficManager::UniteActiveMwms(std::set<MwmSet::MwmId> & activeMwms) const
{
  activeMwms.insert(m_activeDrapeMwms.cbegin(), m_activeDrapeMwms.cend());
  activeMwms.insert(m_activeRoutingMwms.cbegin(), m_activeRoutingMwms.cend());
}

void TrafficManager::ShrinkCacheToAllowableSize()
{
  // Calculating number of different active mwms.
  std::set<MwmSet::MwmId> activeMwms;
  UniteActiveMwms(activeMwms);
  size_t const numActiveMwms = activeMwms.size();

  if (m_currentCacheSizeBytes > m_maxCacheSizeBytes && m_mwmCache.size() > numActiveMwms)
  {
    std::multimap<time_point<steady_clock>, MwmSet::MwmId> seenTimings;
    for (auto const & mwmInfo : m_mwmCache)
      seenTimings.insert(std::make_pair(mwmInfo.second.m_lastActiveTime, mwmInfo.first));

    auto itSeen = seenTimings.begin();
    while (m_currentCacheSizeBytes > m_maxCacheSizeBytes && m_mwmCache.size() > numActiveMwms &&
           itSeen != seenTimings.end())
    {
      ClearCache(itSeen->second);
      ++itSeen;
    }
  }
}

void TrafficManager::ClearCache(MwmSet::MwmId const & mwmId)
{
  auto const it = m_mwmCache.find(mwmId);
  if (it == m_mwmCache.end())
    return;

  if (it->second.m_isLoaded)
  {
    ASSERT_GREATER_OR_EQUAL(m_currentCacheSizeBytes, it->second.m_dataSize, ());
    m_currentCacheSizeBytes -= it->second.m_dataSize;

    m_drapeEngine.SafeCall(&df::DrapeEngine::ClearTrafficCache, mwmId);

    GetPlatform().RunTask(Platform::Thread::Gui, [this, mwmId]() { m_observer.OnTrafficInfoRemoved(mwmId); });
  }
  m_mwmCache.erase(it);
  m_trafficETags.erase(mwmId);
  m_activeDrapeMwms.erase(mwmId);
  m_activeRoutingMwms.erase(mwmId);
  m_lastDrapeMwmsByRect.clear();
  m_lastRoutingMwmsByRect.clear();
}

bool TrafficManager::IsEnabled() const
{
  return m_state != TrafficState::Disabled;
}

// static
bool TrafficManager::ShouldDropData(traffic::TrafficInfo::Availability availability,
                                    steady_clock::duration timeSinceLastResponse)
{
  using Availability = traffic::TrafficInfo::Availability;
  switch (availability)
  {
  case Availability::IsAvailable: return false;
  // The server answered that it has nothing usable for the region.
  case Availability::NoData:
  case Availability::ExpiredData:
  case Availability::ExpiredApp: return true;
  // There was no answer: the last known traffic is good for a while.
  case Availability::Unknown: return timeSinceLastResponse >= kOutdatedDataTimeout;
  }
  UNREACHABLE();
}

// static
bool TrafficManager::ShouldRequestData(TrafficState state, bool isPaused)
{
  return state != TrafficState::Disabled && !isPaused;
}

void TrafficManager::UpdateState()
{
  if (!IsEnabled())
    return;

  auto const currentTime = steady_clock::now();
  auto maxPassedTime = steady_clock::duration::zero();

  bool waiting = false;
  bool networkError = false;
  bool expiredApp = false;
  bool expiredData = false;
  bool noData = false;

  for (MwmSet::MwmId const & mwmId : m_activeDrapeMwms)
  {
    auto it = m_mwmCache.find(mwmId);
    ASSERT(it != m_mwmCache.end(), ());

    if (it->second.m_isWaitingForResponse)
    {
      waiting = true;
    }
    else
    {
      expiredApp |= it->second.m_lastAvailability == traffic::TrafficInfo::Availability::ExpiredApp;
      expiredData |= it->second.m_lastAvailability == traffic::TrafficInfo::Availability::ExpiredData;
      noData |= it->second.m_lastAvailability == traffic::TrafficInfo::Availability::NoData;

      if (it->second.m_isLoaded)
      {
        auto const timeSinceLastResponse = currentTime - it->second.m_lastResponseTime;
        if (timeSinceLastResponse > maxPassedTime)
          maxPassedTime = timeSinceLastResponse;
      }
      else if (it->second.m_failedRequestsCount > 0)
      {
        networkError = true;
      }
    }
  }

  if (networkError || maxPassedTime >= kNetworkErrorTimeout)
    ChangeState(TrafficState::NetworkError);
  else if (waiting)
    ChangeState(TrafficState::WaitingData);
  else if (expiredApp)
    ChangeState(TrafficState::ExpiredApp);
  else if (expiredData)
    ChangeState(TrafficState::ExpiredData);
  else if (noData)
    ChangeState(TrafficState::NoData);
  else if (maxPassedTime >= kOutdatedDataTimeout)
    ChangeState(TrafficState::Outdated);
  else
    ChangeState(TrafficState::Enabled);
}

void TrafficManager::ChangeState(TrafficState newState)
{
  if (m_state == newState)
    return;

  m_state = newState;

  GetPlatform().RunTask(Platform::Thread::Gui, [this, newState]()
  {
    if (m_onStateChangedFn != nullptr)
      m_onStateChangedFn(newState);
  });
}

void TrafficManager::OnEnterForeground()
{
  Resume();
}

void TrafficManager::OnEnterBackground()
{
  Pause();
}

void TrafficManager::Pause()
{
  m_isPaused = true;
}

void TrafficManager::Resume()
{
  if (!m_isPaused)
    return;

  m_isPaused = false;
  Invalidate();
}

void TrafficManager::SetSimplifiedColorScheme(bool simplified)
{
  m_hasSimplifiedColorScheme = simplified;
  m_drapeEngine.SafeCall(&df::DrapeEngine::SetSimplifiedTrafficColors, simplified);
}

std::string DebugPrint(TrafficManager::ResponseAction action)
{
  switch (action)
  {
  case TrafficManager::ResponseAction::Update: return "Update";
  case TrafficManager::ResponseAction::Clear: return "Clear";
  case TrafficManager::ResponseAction::Keep: return "Keep";
  case TrafficManager::ResponseAction::RequestAgain: return "RequestAgain";
  }
  UNREACHABLE();
}

std::string DebugPrint(TrafficManager::TrafficState state)
{
  switch (state)
  {
  case TrafficManager::TrafficState::Disabled: return "Disabled";
  case TrafficManager::TrafficState::Enabled: return "Enabled";
  case TrafficManager::TrafficState::WaitingData: return "WaitingData";
  case TrafficManager::TrafficState::Outdated: return "Outdated";
  case TrafficManager::TrafficState::NoData: return "NoData";
  case TrafficManager::TrafficState::NetworkError: return "NetworkError";
  case TrafficManager::TrafficState::ExpiredData: return "ExpiredData";
  case TrafficManager::TrafficState::ExpiredApp: return "ExpiredApp";
  default: ASSERT(false, ("Unknown state"));
  }
  return "Unknown";
}
