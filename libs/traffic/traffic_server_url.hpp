#pragma once

#include <string>
#include <string_view>

namespace traffic
{
inline constexpr std::string_view kBaseUrlSettingsKey = "TrafficBaseUrl";
inline constexpr std::string_view kReportBaseUrlSettingsKey = "TrafficReportBaseUrl";

// Whether a debug build takes |url| as a server: https://, or http:// to this computer or to the computer that runs
// the Android emulator (10.0.2.2), for a test server.
bool IsAcceptableServerUrl(std::string_view url);

// The URL of a server from the URL the build has, |builtInUrl|, and the runtime override |overrideUrl| (empty if none).
// A release build uses |builtInUrl|, and only if it is https://: an override saved by a debug or an older build is
// ignored there. A debug build uses |overrideUrl| if IsAcceptableServerUrl(), |builtInUrl| otherwise.
// An empty result means that there is no server.
std::string ChooseServerUrl(std::string_view builtInUrl, std::string const & overrideUrl, bool isDebugBuild);

// The traffic data server: ChooseServerUrl() of TRAFFIC_DATA_BASE_URL and the stored override, for this build.
std::string GetBaseUrl();
// Sets the runtime override of the traffic data URL. An empty |url| removes the override.
void SetBaseUrl(std::string const & url);

// The crowd report server: the same for TRAFFIC_REPORT_BASE_URL. An empty result means that nothing is observed and
// nothing is sent.
std::string GetReportBaseUrl();
void SetReportBaseUrl(std::string const & url);

// A debug command about traffic, typed in the search bar.
struct DebugCommand
{
  enum class Type
  {
    None,
    LayerOn,
    LayerOff,
    ShowServer,
    SetServer,
    ResetServer,
    // Crowd reports: a build without TRAFFIC_CROWD_REPORTS does not act on these.
    SharingOn,
    SharingOff,
    SetReportServer,
    ResetReportServer
  };

  Type m_type = Type::None;
  std::string_view m_url;  // SetServer and SetReportServer only, as typed.
};

// A search query can also come from a link, from a web page or another app. The commands that turn the layer or
// sharing on and that choose a server would let a link send requests anywhere, or bypass the consent dialog: they are
// recognised only when |isDebugBuild|. The commands that turn something off, remove a server or show it work in every
// build.
DebugCommand ParseDebugCommand(std::string_view query, bool isDebugBuild);
}  // namespace traffic
