#pragma once

#include "traffic/crowd_report.hpp"

#include <chrono>
#include <cstddef>
#include <cstdint>
#include <functional>
#include <memory>
#include <string>

namespace platform
{
class HttpClient;
}

namespace traffic
{
// The request that posts |body| to |url|: no cookie, no redirect, a fixed User-Agent, sent once and not logged.
platform::HttpClient MakeReportRequest(std::string const & url, std::string const & body);

// Sends every crowd report as its own request after its own random delay, so that the server can not link reports
// to one trip by the order or the timing of their arrival. A failed request is not retried and nothing is logged.
class CrowdReportSender
{
public:
  static uint32_t constexpr kMaxDelaySec = 60;
  static size_t constexpr kMaxPending = 32;  // more than a drive produces in a minute; the rest is dropped

  using Post = std::function<void(std::string const & url, std::string const & body)>;
  using RunLater = std::function<void(std::chrono::seconds delay, std::function<void()> && task)>;
  using RandomDelay = std::function<uint32_t()>;  // in [0, kMaxDelaySec]

  // The defaults post with platform::HttpClient on Platform::Thread::Network and use std::random_device.
  CrowdReportSender();
  CrowdReportSender(Post post, RunLater runLater, RandomDelay randomDelay);
  ~CrowdReportSender();

  CrowdReportSender(CrowdReportSender &&) noexcept;
  CrowdReportSender & operator=(CrowdReportSender &&) noexcept;

  // |baseUrl| ends with a slash or not; the request goes to <baseUrl>/report.
  void Send(std::string const & baseUrl, CrowdReport const & report);
  // Reports that have not been sent yet never will be.
  void DropPending();

private:
  struct State;

  void Invalidate();

  Post m_post;
  RunLater m_runLater;
  RandomDelay m_randomDelay;
  std::shared_ptr<State> m_state;
};
}  // namespace traffic
