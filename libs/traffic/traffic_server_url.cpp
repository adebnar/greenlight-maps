#include "traffic/traffic_server_url.hpp"

#include "platform/settings.hpp"

#include "base/base.hpp"

#include <algorithm>
#include <array>
#include <cctype>

#include "private.h"

namespace traffic
{
namespace
{
std::string_view constexpr kHttps = "https://";
std::string_view constexpr kHttp = "http://";

constexpr bool IsHttpsOrEmpty(std::string_view url)
{
  return url.empty() || (url.starts_with(kHttps) && url.size() > kHttps.size());
}

// A release build has no other servers than these.
#ifndef DEBUG
static_assert(IsHttpsOrEmpty(TRAFFIC_DATA_BASE_URL), "TRAFFIC_DATA_BASE_URL must be https:// or empty");
static_assert(IsHttpsOrEmpty(TRAFFIC_REPORT_BASE_URL), "TRAFFIC_REPORT_BASE_URL must be https:// or empty");
#endif

bool EqualNoCase(std::string_view lower, std::string_view s)
{
  return lower.size() == s.size() && std::equal(lower.begin(), lower.end(), s.begin(), [](char a, char b)
  { return a == std::tolower(static_cast<unsigned char>(b)); });
}

std::string GetStored(std::string_view key)
{
  std::string url;
  settings::Get(key, url);
  return url;
}

void SetStored(std::string_view key, std::string const & url)
{
  if (url.empty())
    settings::Delete(key);
  else
    settings::Set(key, url);
}
}  // namespace

bool IsAcceptableServerUrl(std::string_view url)
{
  if (EqualNoCase(kHttps, url.substr(0, kHttps.size())))
    return url.size() > kHttps.size();
  if (!EqualNoCase(kHttp, url.substr(0, kHttp.size())))
    return false;

  // Only the host and the port: anything else in the authority, such as "user@", could name another host.
  auto const rest = url.substr(kHttp.size());
  auto const authority = rest.substr(0, rest.find('/'));
  auto host = authority;
  if (auto const portStart = authority.rfind(':');
      portStart != std::string_view::npos && authority.find(']', portStart) == std::string_view::npos)
  {
    auto const port = authority.substr(portStart + 1);
    if (port.empty() || !std::all_of(port.begin(), port.end(), [](char c) { return c >= '0' && c <= '9'; }))
      return false;
    host = authority.substr(0, portStart);
  }
  return std::ranges::any_of(std::array<std::string_view, 4>{"127.0.0.1", "localhost", "[::1]", "10.0.2.2"},
                             [host](std::string_view local) { return EqualNoCase(local, host); });
}

std::string ChooseServerUrl(std::string_view builtInUrl, std::string const & overrideUrl, bool isDebugBuild)
{
  if (!isDebugBuild)
    return IsHttpsOrEmpty(builtInUrl) ? std::string(builtInUrl) : std::string();
  return IsAcceptableServerUrl(overrideUrl) ? overrideUrl : std::string(builtInUrl);
}

std::string GetBaseUrl()
{
  return ChooseServerUrl(TRAFFIC_DATA_BASE_URL, GetStored(kBaseUrlSettingsKey), IF_DEBUG_ELSE(true, false));
}

void SetBaseUrl(std::string const & url)
{
  SetStored(kBaseUrlSettingsKey, url);
}

std::string GetReportBaseUrl()
{
  return ChooseServerUrl(TRAFFIC_REPORT_BASE_URL, GetStored(kReportBaseUrlSettingsKey), IF_DEBUG_ELSE(true, false));
}

void SetReportBaseUrl(std::string const & url)
{
  SetStored(kReportBaseUrlSettingsKey, url);
}

DebugCommand ParseDebugCommand(std::string_view query, bool isDebugBuild)
{
  using Type = DebugCommand::Type;
  struct Command
  {
    std::string_view m_text;
    Type m_type;
    bool m_debugOnly;
    // The text is followed by a URL.
    bool m_hasUrl;
  };
  static Command constexpr kCommands[] = {
      {"?no-traffic-layer", Type::LayerOff, false, false},
      {"?no-traffic-server", Type::ResetServer, false, false},
      {"?traffic-server", Type::ShowServer, false, false},
      {"?no-traffic-sharing", Type::SharingOff, false, false},
      {"?no-traffic-report-server", Type::ResetReportServer, false, false},
      {"?traffic-layer", Type::LayerOn, true, false},
      {"?traffic-sharing", Type::SharingOn, true, false},
      {"?traffic-server:", Type::SetServer, true, true},
      {"?traffic-report-server:", Type::SetReportServer, true, true},
  };

  for (auto const & command : kCommands)
  {
    if (command.m_debugOnly && !isDebugBuild)
      continue;
    if (command.m_hasUrl ? query.starts_with(command.m_text) : query == command.m_text)
      return {command.m_type, command.m_hasUrl ? query.substr(command.m_text.size()) : std::string_view()};
  }
  return {};
}
}  // namespace traffic
