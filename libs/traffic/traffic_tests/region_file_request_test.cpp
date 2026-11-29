#include "testing/testing.hpp"

#include "traffic/traffic_info.hpp"

#include "std/target_os.hpp"

#include <cstdint>
#include <string>
#include <thread>
#include <vector>

#ifndef OMIM_OS_WINDOWS
#include <netinet/in.h>
#include <sys/socket.h>
#include <unistd.h>

namespace region_file_request_test
{
using namespace traffic;

// Answers one request on 127.0.0.1 with |answer|, whatever the request is.
class OneAnswerServer
{
public:
  explicit OneAnswerServer(std::string answer) : m_answer(std::move(answer))
  {
    m_socket = socket(AF_INET, SOCK_STREAM, 0);
    CHECK_GREATER_OR_EQUAL(m_socket, 0, ());
    sockaddr_in address{};
    address.sin_family = AF_INET;
    address.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
    socklen_t size = sizeof(address);
    CHECK_EQUAL(bind(m_socket, reinterpret_cast<sockaddr *>(&address), size), 0, ());
    CHECK_EQUAL(listen(m_socket, 1), 0, ());
    CHECK_EQUAL(getsockname(m_socket, reinterpret_cast<sockaddr *>(&address), &size), 0, ());
    m_port = ntohs(address.sin_port);
    m_thread = std::thread([this] { Serve(); });
  }

  ~OneAnswerServer()
  {
    m_thread.join();
    close(m_socket);
  }

  std::string Url() const { return "http://127.0.0.1:" + std::to_string(m_port) + "/261110/Region.traffic"; }

private:
  void Serve()
  {
    int const client = accept(m_socket, nullptr, nullptr);
    if (client < 0)
      return;
#ifdef SO_NOSIGPIPE
    int const on = 1;
    setsockopt(client, SOL_SOCKET, SO_NOSIGPIPE, &on, sizeof(on));
#endif
#ifndef MSG_NOSIGNAL
#define MSG_NOSIGNAL 0
#endif
    // The request ends with an empty line.
    std::string request;
    char buffer[4096];
    while (request.find("\r\n\r\n") == std::string::npos)
    {
      auto const n = recv(client, buffer, sizeof(buffer), 0);
      if (n <= 0)
        break;
      request.append(buffer, static_cast<size_t>(n));
    }
    // The client hangs up when it has read enough; the rest is not sent.
    for (size_t sent = 0; sent < m_answer.size();)
    {
      auto const n = send(client, m_answer.data() + sent, m_answer.size() - sent, MSG_NOSIGNAL);
      if (n <= 0)
        break;
      sent += static_cast<size_t>(n);
    }
    close(client);
  }

  std::string m_answer;
  int m_socket = -1;
  uint16_t m_port = 0;
  std::thread m_thread;
};

std::string Answer(std::string const & status, std::string const & body, bool withLength)
{
  std::string answer = "HTTP/1.1 " + status + "\r\nETag: \"new\"\r\nConnection: close\r\n";
  if (withLength)
    answer += "Content-Length: " + std::to_string(body.size()) + "\r\n";
  return answer + "\r\n" + body;
}

struct Outcome
{
  RegionFileResponse m_response;
  std::string m_etag = "\"old\"";
  size_t m_decodedSize = 0;
  bool m_decoded = false;
};

// A map of version 261110; the app knows of maps of |currentDataVersion|.
Outcome Request(std::string const & answer, int64_t currentDataVersion = 261110)
{
  OneAnswerServer server(answer);
  Outcome outcome;
  outcome.m_response = RequestRegionFileAt(server.Url(), 261110, outcome.m_etag, currentDataVersion,
                                           [&outcome](std::vector<uint8_t> const & data)
  {
    outcome.m_decoded = true;
    outcome.m_decodedSize = data.size();
  });
  return outcome;
}

UNIT_TEST(RegionFile_BodyUpToTheLimitIsRead)
{
  for (bool const withLength : {true, false})
  {
    for (size_t const size : {size_t{5000}, kMaxRegionFileSize})
    {
      auto const outcome = Request(Answer("200 OK", std::string(size, 'x'), withLength));
      TEST(outcome.m_response.m_status == RegionFileStatus::New, (size, withLength));
      TEST(outcome.m_decoded, (size, withLength));
      TEST_EQUAL(outcome.m_decodedSize, size, (withLength));
      TEST_EQUAL(outcome.m_etag, "\"new\"", (size, withLength));
    }
  }
}

// A body that is too large is an error, as if the server did not answer: the last traffic stays for a while.
UNIT_TEST(RegionFile_TooLargeBodyIsAnError)
{
  for (bool const withLength : {true, false})
  {
    for (size_t const size : {kMaxRegionFileSize + 1, 3 * kMaxRegionFileSize})
    {
      auto const outcome = Request(Answer("200 OK", std::string(size, 'x'), withLength));
      TEST(outcome.m_response.m_status == RegionFileStatus::Error, (size, withLength));
      TEST_EQUAL(outcome.m_response.m_availability, TrafficInfo::Availability::Unknown, (size, withLength));
      TEST(!outcome.m_decoded, (size, withLength));
      TEST_EQUAL(outcome.m_etag, "\"old\"", (size, withLength));
    }
  }
}

UNIT_TEST(RegionFile_NotFoundBodyIsRead)
{
  auto const outcome = Request(Answer("404 Not Found", "261201", true), 261201);
  TEST(outcome.m_response.m_status == RegionFileStatus::NotFound, ());
  TEST_EQUAL(outcome.m_response.m_availability, TrafficInfo::Availability::ExpiredData, ());

  auto const tooLarge = Request(Answer("404 Not Found", std::string(kMaxRegionFileSize + 1, '1'), true));
  TEST(tooLarge.m_response.m_status == RegionFileStatus::Error, ());
}
}  // namespace region_file_request_test
#endif  // OMIM_OS_WINDOWS
