#include "testing/testing.hpp"

#include "traffic/traffic_server_url.hpp"

#include "base/base.hpp"

#include <initializer_list>
#include <string>
#include <tuple>

#include "private.h"

namespace traffic_server_url_test
{
using namespace traffic;

UNIT_TEST(ServerUrl_Acceptable)
{
  for (auto const * url :
       {"https://traffic.example.org/", "https://storage.googleapis.com/bucket/", "http://127.0.0.1:8000/",
        "http://localhost:8000/", "http://10.0.2.2:8782/", "HTTP://LOCALHOST/", "http://[::1]:8000/"})
  {
    TEST(IsAcceptableServerUrl(url), (url));
  }

  for (auto const * url :
       {"", "http://evil.example/", "http://192.168.1.10:8000/", "http://127.0.0.1.evil.example/",
        "http://localhost.evil.example/", "http://localhost@evil.example/", "http://evil.example@127.0.0.1/",
        "http://127.0.0.1:80@evil.example/", "http://10.0.2.20/", "http://127.0.0.1:x/", "ftp://127.0.0.1/", "https://",
        "http://", "127.0.0.1:8000/", " https://traffic.example.org/", "file:///sdcard/"})
  {
    TEST(!IsAcceptableServerUrl(url), (url));
  }
}

// An override saved by a debug build, or by an older build, does not reach a release build.
UNIT_TEST(ServerUrl_ReleaseBuildUsesTheBuiltInUrlOnly)
{
  std::string const kBuiltIn = "https://traffic.example.org/";
  for (auto const * url : {"", "https://other.example.org/", "http://127.0.0.1:8000/", "http://evil.example/"})
    TEST_EQUAL(ChooseServerUrl(kBuiltIn, url, false /* isDebugBuild */), kBuiltIn, (url));

  // A built-in URL that is not https is no server; empty stays none.
  TEST_EQUAL(ChooseServerUrl("http://traffic.example.org/", "", false), "", ());
  TEST_EQUAL(ChooseServerUrl("http://traffic.example.org/", "https://other.example.org/", false), "", ());
  TEST_EQUAL(ChooseServerUrl("", "https://other.example.org/", false), "", ());
}

UNIT_TEST(ServerUrl_DebugBuildTakesAnAcceptableOverride)
{
  std::string const kBuiltIn = "https://traffic.example.org/";
  for (auto const * url : {"https://other.example.org/", "http://127.0.0.1:8000/", "http://10.0.2.2:8790/"})
    TEST_EQUAL(ChooseServerUrl(kBuiltIn, url, true /* isDebugBuild */), url, ());
  for (auto const * url : {"", "http://evil.example/", "http://192.168.1.10:8790/", "ftp://127.0.0.1/"})
    TEST_EQUAL(ChooseServerUrl(kBuiltIn, url, true), kBuiltIn, (url));
  TEST_EQUAL(ChooseServerUrl("", "", true), "", ());
}

// The traffic and the report server follow the same rules.
UNIT_TEST(ServerUrl_StoredOverrides)
{
  for (auto const & [get, set, builtIn] :
       {std::tuple{&GetBaseUrl, &SetBaseUrl, std::string(TRAFFIC_DATA_BASE_URL)},
        std::tuple{&GetReportBaseUrl, &SetReportBaseUrl, std::string(TRAFFIC_REPORT_BASE_URL)}})
  {
    set("http://127.0.0.1:8000/");
    TEST_EQUAL(get(), IF_DEBUG_ELSE("http://127.0.0.1:8000/", builtIn), ());
    set("https://other.example.org/");
    TEST_EQUAL(get(), IF_DEBUG_ELSE("https://other.example.org/", builtIn), ());
    set("http://192.168.1.10:8790/");
    TEST_EQUAL(get(), builtIn, ());
    set("");
    TEST_EQUAL(get(), builtIn, ());
  }
}

// A search query can come from a link: what turns the layer or sharing on or chooses a server is a command in debug
// builds only.
UNIT_TEST(ServerUrl_DebugCommands)
{
  using T = DebugCommand::Type;
  for (bool const isDebugBuild : {false, true})
  {
    TEST(ParseDebugCommand("?no-traffic-layer", isDebugBuild).m_type == T::LayerOff, (isDebugBuild));
    TEST(ParseDebugCommand("?no-traffic-server", isDebugBuild).m_type == T::ResetServer, (isDebugBuild));
    TEST(ParseDebugCommand("?traffic-server", isDebugBuild).m_type == T::ShowServer, (isDebugBuild));
    TEST(ParseDebugCommand("?no-traffic-sharing", isDebugBuild).m_type == T::SharingOff, (isDebugBuild));
    TEST(ParseDebugCommand("?no-traffic-report-server", isDebugBuild).m_type == T::ResetReportServer, (isDebugBuild));
    for (auto const * query : {"traffic-layer", "?traffic-layer ", "?Traffic-layer", "?traffic-sharing ", "",
                               "?traffic-report-server", "?traffic", "?all-types"})
    {
      TEST(ParseDebugCommand(query, isDebugBuild).m_type == T::None, (query, isDebugBuild));
    }
  }

  for (auto const * query : {"?traffic-layer", "?traffic-sharing", "?traffic-server:http://evil.example/",
                             "?traffic-server:https://example.org/", "?traffic-report-server:https://example.org/"})
  {
    TEST(ParseDebugCommand(query, false).m_type == T::None, (query));
  }

  TEST(ParseDebugCommand("?traffic-layer", true).m_type == T::LayerOn, ());
  TEST(ParseDebugCommand("?traffic-sharing", true).m_type == T::SharingOn, ());
  auto const set = ParseDebugCommand("?traffic-server:https://example.org/", true);
  TEST(set.m_type == T::SetServer, ());
  TEST_EQUAL(set.m_url, "https://example.org/", ());
  auto const setReport = ParseDebugCommand("?traffic-report-server:https://example.org/", true);
  TEST(setReport.m_type == T::SetReportServer, ());
  TEST_EQUAL(setReport.m_url, "https://example.org/", ());
}
}  // namespace traffic_server_url_test
