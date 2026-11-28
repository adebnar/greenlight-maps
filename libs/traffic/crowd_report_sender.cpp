#include "traffic/crowd_report_sender.hpp"

#include "platform/http_client.hpp"
#include "platform/platform.hpp"

#include <algorithm>
#include <mutex>
#include <random>
#include <utility>

namespace traffic
{
// Shared with the delayed tasks, which may run after the sender is gone or after DropPending().
struct CrowdReportSender::State
{
  std::mutex m_mutex;
  uint64_t m_generation = 0;
  size_t m_pending = 0;
};

platform::HttpClient MakeReportRequest(std::string const & url, std::string const & body)
{
  platform::HttpClient request(url);
  request.SetBodyData(body, "application/json");
  request.SetRawHeader("User-Agent", "traffic-report/1");
  request.SetTimeout(10);
  request.SetNoRetryNoLog(true);
  return request;
}

namespace
{
void PostWithHttpClient(std::string const & url, std::string const & body)
{
  // The result is ignored: no retry, no log.
  MakeReportRequest(url, body).RunHttpRequest();
}

void RunLaterOnNetworkThread(std::chrono::seconds delay, std::function<void()> && task)
{
  GetPlatform().RunDelayedTask(Platform::Thread::Network, delay, std::move(task));
}
}  // namespace

CrowdReportSender::CrowdReportSender()
  : CrowdReportSender(
        PostWithHttpClient, RunLaterOnNetworkThread,
        [engine = std::mt19937(std::random_device{}())]() mutable
        { return std::uniform_int_distribution<uint32_t>(0, kMaxDelaySec)(engine); })
{}

CrowdReportSender::CrowdReportSender(Post post, RunLater runLater, RandomDelay randomDelay)
  : m_post(std::move(post))
  , m_runLater(std::move(runLater))
  , m_randomDelay(std::move(randomDelay))
  , m_state(std::make_shared<State>())
{}

CrowdReportSender::~CrowdReportSender()
{
  Invalidate();
}

CrowdReportSender::CrowdReportSender(CrowdReportSender &&) noexcept = default;

CrowdReportSender & CrowdReportSender::operator=(CrowdReportSender && other) noexcept
{
  if (this != &other)
  {
    Invalidate();
    m_post = std::move(other.m_post);
    m_runLater = std::move(other.m_runLater);
    m_randomDelay = std::move(other.m_randomDelay);
    m_state = std::move(other.m_state);
  }
  return *this;
}

void CrowdReportSender::Send(std::string const & baseUrl, CrowdReport const & report)
{
  if (baseUrl.empty() || !m_state)
    return;

  uint64_t generation;
  {
    std::lock_guard lock(m_state->m_mutex);
    if (m_state->m_pending >= kMaxPending)
      return;
    ++m_state->m_pending;
    generation = m_state->m_generation;
  }

  std::string url = baseUrl;
  if (url.back() != '/')
    url += '/';
  url += "report";

  auto const delay = std::chrono::seconds(std::min(m_randomDelay(), kMaxDelaySec));
  m_runLater(delay, [state = m_state, post = m_post, url = std::move(url), body = ToJson(report), generation]()
  {
    {
      std::lock_guard lock(state->m_mutex);
      if (state->m_generation != generation)
        return;
      --state->m_pending;
    }
    post(url, body);
  });
}

void CrowdReportSender::DropPending()
{
  Invalidate();
}

void CrowdReportSender::Invalidate()
{
  if (!m_state)
    return;
  std::lock_guard lock(m_state->m_mutex);
  ++m_state->m_generation;
  m_state->m_pending = 0;
}
}  // namespace traffic
