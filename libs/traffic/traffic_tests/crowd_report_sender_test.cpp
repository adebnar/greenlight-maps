#include "testing/testing.hpp"

#include "traffic/crowd_report.hpp"
#include "traffic/crowd_report_sender.hpp"

#include "platform/http_client.hpp"

#include <chrono>
#include <cstdint>
#include <functional>
#include <map>
#include <memory>
#include <queue>
#include <string>
#include <utility>
#include <vector>

namespace crowd_report_sender_test
{
using namespace traffic;

// Runs the delayed tasks in delay order, all on the calling thread.
struct Fixture
{
  Fixture()
  {
    m_sender = std::make_unique<CrowdReportSender>(
        [this](std::string const & url, std::string const & body) { m_posted.emplace_back(url, body); },
        [this](std::chrono::seconds delay, std::function<void()> && task)
        { m_tasks.emplace(delay.count(), std::move(task)); },
        [this]()
        {
          if (m_delays.empty())
            return uint32_t{0};
          auto const d = m_delays.front();
          m_delays.pop();
          return d;
        });
  }

  void RunAll()
  {
    auto tasks = std::move(m_tasks);
    m_tasks.clear();
    for (auto & [delay, task] : tasks)
      task();
  }

  std::unique_ptr<CrowdReportSender> m_sender;
  std::multimap<int64_t, std::function<void()>> m_tasks;
  std::queue<uint32_t> m_delays;
  std::vector<std::pair<std::string, std::string>> m_posted;
};

CrowdReport MakeReport(uint32_t featureId)
{
  CrowdReport r;
  r.m_region = "US_Minnesota_Minneapolis";
  r.m_mapVersion = 261110;
  r.m_featureId = featureId;
  r.m_firstSegment = 1;
  r.m_lastSegment = 2;
  r.m_group = SpeedGroup::G1;
  r.m_time = 1795881600;
  return r;
}

UNIT_CLASS_TEST(Fixture, CrowdReportSender_PostsOnlyWhenTaskRuns)
{
  m_sender->Send("https://example.org/t", MakeReport(1));
  TEST(m_posted.empty(), ());
  TEST_EQUAL(m_tasks.size(), 1, ());
  RunAll();
  TEST_EQUAL(m_posted.size(), 1, ());
  TEST_EQUAL(m_posted[0].first, "https://example.org/t/report", ());
  TEST_EQUAL(m_posted[0].second, ToJson(MakeReport(1)), ());
}

UNIT_CLASS_TEST(Fixture, CrowdReportSender_TrailingSlash)
{
  m_sender->Send("https://example.org/t/", MakeReport(1));
  RunAll();
  TEST_EQUAL(m_posted.size(), 1, ());
  TEST_EQUAL(m_posted[0].first, "https://example.org/t/report", ());
}

UNIT_CLASS_TEST(Fixture, CrowdReportSender_OwnDelayAndOrder)
{
  m_delays.push(50);
  m_delays.push(10);
  m_delays.push(30);
  m_sender->Send("https://x.org", MakeReport(1));
  m_sender->Send("https://x.org", MakeReport(2));
  m_sender->Send("https://x.org", MakeReport(3));
  TEST_EQUAL(m_tasks.size(), 3, ());
  TEST(m_tasks.count(50) == 1 && m_tasks.count(10) == 1 && m_tasks.count(30) == 1, ());
  RunAll();
  TEST_EQUAL(m_posted.size(), 3, ());
  TEST_EQUAL(m_posted[0].second, ToJson(MakeReport(2)), ());
  TEST_EQUAL(m_posted[1].second, ToJson(MakeReport(3)), ());
  TEST_EQUAL(m_posted[2].second, ToJson(MakeReport(1)), ());
}

UNIT_CLASS_TEST(Fixture, CrowdReportSender_DropPending)
{
  m_sender->Send("https://x.org", MakeReport(1));
  m_sender->Send("https://x.org", MakeReport(2));
  m_sender->DropPending();
  RunAll();
  TEST(m_posted.empty(), ());

  m_sender->Send("https://x.org", MakeReport(3));
  RunAll();
  TEST_EQUAL(m_posted.size(), 1, ());
  TEST_EQUAL(m_posted[0].second, ToJson(MakeReport(3)), ());
}

UNIT_CLASS_TEST(Fixture, CrowdReportSender_MaxPending)
{
  for (size_t i = 0; i < CrowdReportSender::kMaxPending + 1; ++i)
    m_sender->Send("https://x.org", MakeReport(static_cast<uint32_t>(i)));
  TEST_EQUAL(m_tasks.size(), CrowdReportSender::kMaxPending, ());
  RunAll();
  TEST_EQUAL(m_posted.size(), CrowdReportSender::kMaxPending, ());

  // Room again once the tasks have run.
  m_sender->Send("https://x.org", MakeReport(100));
  TEST_EQUAL(m_tasks.size(), 1, ());
}

UNIT_CLASS_TEST(Fixture, CrowdReportSender_EmptyBaseUrl)
{
  m_sender->Send("", MakeReport(1));
  TEST(m_tasks.empty(), ());
  RunAll();
  TEST(m_posted.empty(), ());
}

UNIT_CLASS_TEST(Fixture, CrowdReportSender_DestroyedWithPendingTasks)
{
  m_sender->Send("https://x.org", MakeReport(1));
  m_sender->Send("https://x.org", MakeReport(2));
  m_sender.reset();
  RunAll();
  TEST(m_posted.empty(), ());
}
// A report request is sent once and leaves no trace in the log: a retry could deliver it twice, a log line would keep
// the moment it left.
UNIT_TEST(CrowdReportSender_Request)
{
  auto const request = MakeReportRequest("https://x.org/report", R"({"r":"US"})");
  TEST_EQUAL(request.UrlRequested(), "https://x.org/report", ());
  TEST_EQUAL(request.HttpMethod(), "POST", ());
  TEST(request.IsNoRetryNoLog(), ());
  TEST(!platform::HttpClient("https://x.org/").IsNoRetryNoLog(), ());
}
}  // namespace crowd_report_sender_test
