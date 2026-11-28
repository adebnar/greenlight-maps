import http.client
import io
import json
import unittest
import urllib.error

from traffic_server import gcs

TOKEN = "ya29.SECRET-TOKEN"


def token_json(token: str = TOKEN, expires_in: int = 3600) -> bytes:
    return json.dumps({"access_token": token, "expires_in": expires_in, "token_type": "Bearer"}).encode()


def http_error(code: int, reason: str, body: bytes = b"") -> urllib.error.HTTPError:
    return urllib.error.HTTPError("https://storage.invalid/", code, reason, {}, io.BytesIO(body))


class FakeResponse:
    def __init__(self, body: bytes):
        self._body = body

    def read(self, amount=-1):
        return self._body if amount < 0 else self._body[:amount]

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class FakeOpener:
    """Stands for urllib.request.urlopen: no test touches the network."""

    def __init__(self, *answers):
        self.answers = list(answers)
        self.requests = []
        self.timeouts = []

    def __call__(self, request, timeout=None):
        self.requests.append(request)
        self.timeouts.append(timeout)
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return FakeResponse(answer)


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def client(*answers, clock=None):
    opener = FakeOpener(*answers)
    return gcs.Client(opener, clock or Clock()), opener


class TokenTest(unittest.TestCase):
    def test_token_comes_from_the_metadata_server(self):
        c, opener = client(token_json(), b"data")
        c.read("b", "n")
        request = opener.requests[0]
        self.assertEqual(
            request.full_url,
            "http://metadata.google.internal/computeMetadata/v1/instance/service-accounts/default/token",
        )
        self.assertEqual(request.get_header("Metadata-flavor"), "Google")
        self.assertEqual(opener.requests[1].get_header("Authorization"), "Bearer " + TOKEN)

    def test_token_is_cached_until_shortly_before_it_expires(self):
        clock = Clock()
        c, opener = client(token_json("first", 3600), b"1", b"2", token_json("second", 3600), b"3", clock=clock)
        c.read("b", "n")
        clock.now += 3600 - gcs.TOKEN_MARGIN_S - 1
        c.read("b", "n")
        # A token that expires while the request is on its way is of no use.
        clock.now += 2
        c.read("b", "n")
        self.assertEqual(
            [r.get_header("Authorization") for r in opener.requests if "metadata" not in r.full_url],
            ["Bearer first", "Bearer first", "Bearer second"],
        )
        self.assertEqual(len(opener.requests), 5)

    def test_token_failure_is_an_oserror(self):
        for answer in (http_error(503, "Unavailable"), urllib.error.URLError("no route"), b"<html>", b'{"expires_in": 5}'):
            with self.subTest(answer=answer):
                c, _ = client(answer)
                with self.assertRaises(OSError) as raised:
                    c.read("b", "n")
                self.assertIn("token", str(raised.exception))

    def test_rejected_token_is_not_kept(self):
        # After a 401 the next call asks the metadata server again.
        c, opener = client(token_json("old"), http_error(401, "Unauthorized"), token_json("new"), b"data")
        with self.assertRaises(OSError):
            c.read("b", "n")
        self.assertEqual(c.read("b", "n"), b"data")
        self.assertEqual(opener.requests[3].get_header("Authorization"), "Bearer new")


class TokenSourceTest(unittest.TestCase):
    """Outside Google Cloud there is no metadata server: the token comes from a function."""

    def test_token_of_the_source_is_used_and_no_metadata_server_is_asked(self):
        opener = FakeOpener(b"data")
        c = gcs.Client(opener, Clock(), token_source=lambda: "mine")
        self.assertEqual(c.read("b", "n"), b"data")
        self.assertEqual(len(opener.requests), 1)
        self.assertEqual(opener.requests[0].get_header("Authorization"), "Bearer mine")

    def test_source_is_asked_again_after_a_while_and_after_a_rejection(self):
        tokens = iter(["one", "two", "three"])
        clock = Clock()
        opener = FakeOpener(b"1", b"2", b"3", http_error(401, "Unauthorized"), b"4")
        c = gcs.Client(opener, clock, token_source=lambda: next(tokens))
        c.read("b", "n")
        c.read("b", "n")
        clock.now += gcs.TOKEN_SOURCE_LIFETIME_S
        c.read("b", "n")
        with self.assertRaises(OSError):
            c.read("b", "n")
        c.read("b", "n")
        self.assertEqual(
            [r.get_header("Authorization") for r in opener.requests],
            ["Bearer one", "Bearer one", "Bearer two", "Bearer two", "Bearer three"],
        )

    def test_failure_of_the_source_is_an_oserror_without_its_output(self):
        def source():
            raise RuntimeError("secret-output")

        for bad in (source, lambda: "", lambda: None):
            c = gcs.Client(FakeOpener(), Clock(), token_source=bad)
            with self.assertRaises(OSError) as raised:
                c.read("b", "n")
            self.assertIn("token", str(raised.exception))
            self.assertNotIn("secret-output", str(raised.exception))


class ReadTest(unittest.TestCase):
    def test_read(self):
        c, opener = client(token_json(), b"data")
        self.assertEqual(c.read("bucket", "261110/R.traffic"), b"data")
        request = opener.requests[1]
        self.assertEqual(request.get_method(), "GET")
        # The name is one path segment: its slash is encoded too.
        self.assertEqual(request.full_url, "https://storage.googleapis.com/storage/v1/b/bucket/o/261110%2FR.traffic?alt=media")

    def test_names_are_encoded(self):
        c, opener = client(token_json(), b"")
        c.read("bucket", "match/261110/Cote d'Ivoire & Côte+#?.match.json")
        self.assertEqual(
            opener.requests[1].full_url,
            "https://storage.googleapis.com/storage/v1/b/bucket/o/"
            "match%2F261110%2FCote%20d%27Ivoire%20%26%20C%C3%B4te%2B%23%3F.match.json?alt=media",
        )

    def test_missing_object_is_none(self):
        c, _ = client(token_json(), http_error(404, "Not Found"))
        self.assertIsNone(c.read("bucket", "name"))

    def test_error_has_status_and_name_but_not_the_token(self):
        c, _ = client(token_json(), http_error(403, "Forbidden", b'{"error": {"message": "no storage.objects.get access"}}'))
        with self.assertRaises(OSError) as raised:
            c.read("bucket", "Cote d'Ivoire.traffic")
        message = str(raised.exception)
        self.assertIn("403", message)
        self.assertIn("bucket/Cote d'Ivoire.traffic", message)
        self.assertIn("storage.objects.get", message)
        self.assertNotIn(TOKEN, message)
        self.assertNotIn(TOKEN, repr(raised.exception))
        # Nothing that a traceback would print either.
        self.assertIsNone(raised.exception.__cause__)
        self.assertTrue(raised.exception.__suppress_context__)

    def test_connection_failures_are_oserrors_with_the_name(self):
        for error in (urllib.error.URLError("timed out"), TimeoutError("timed out"), http.client.IncompleteRead(b"half")):
            with self.subTest(error=type(error).__name__):
                c, _ = client(token_json(), error)
                with self.assertRaises(OSError) as raised:
                    c.read("bucket", "name")
                self.assertIn("bucket/name", str(raised.exception))
                self.assertNotIn(TOKEN, str(raised.exception))

    def test_too_large(self):
        c, _ = client(token_json(), b"x" * 101)
        with self.assertRaises(ValueError):
            c.read("bucket", "name", max_size=100)

    def test_every_request_has_a_timeout(self):
        c, opener = client(token_json(), b"data", b"{}", b"{}")
        c.read("b", "n")
        c.write("b", "n", b"data", "text/plain", "no-store")
        c.list("b", "p")
        self.assertEqual(len(opener.timeouts), 4)
        self.assertTrue(all(t is not None and 0 < t <= 30 for t in opener.timeouts))


def parse_multipart(request):
    content_type = request.get_header("Content-type")
    kind, _, boundary = content_type.partition("; boundary=")
    assert kind == "multipart/related", content_type
    delimiter = b"--" + boundary.encode()
    body = request.data
    assert body.endswith(b"\r\n" + delimiter + b"--\r\n"), body[-80:]
    parts = body[: -len(delimiter) - 6].split(delimiter + b"\r\n")
    assert parts[0] == b"", parts[0]
    result = []
    for part in parts[1:]:
        head, _, content = part.partition(b"\r\n\r\n")
        assert content.endswith(b"\r\n") or part is parts[-1]
        result.append((head.decode(), content[:-2] if part is not parts[-1] else content))
    return result


class WriteTest(unittest.TestCase):
    def test_write_sends_data_and_metadata_in_one_request(self):
        data = bytes(range(256)) + b"\r\n--boundary\r\n"
        c, opener = client(token_json(), b"{}")
        c.write("bucket", "261110/Cote d'Ivoire.traffic", data, "application/octet-stream", "no-cache, max-age=0")
        self.assertEqual(len(opener.requests), 2)
        request = opener.requests[1]
        self.assertEqual(request.get_method(), "POST")
        self.assertEqual(request.full_url, "https://storage.googleapis.com/upload/storage/v1/b/bucket/o?uploadType=multipart")
        self.assertEqual(request.get_header("Authorization"), "Bearer " + TOKEN)
        (meta_head, meta), (data_head, sent) = parse_multipart(request)
        self.assertIn("Content-Type: application/json", meta_head)
        # The object never exists with the default caching of public objects, one hour.
        self.assertEqual(
            json.loads(meta),
            {
                "name": "261110/Cote d'Ivoire.traffic",
                "contentType": "application/octet-stream",
                "cacheControl": "no-cache, max-age=0",
            },
        )
        self.assertIn("Content-Type: application/octet-stream", data_head)
        self.assertEqual(sent, data)

    def test_boundary_is_not_in_the_data(self):
        c, opener = client(token_json(), b"{}", b"{}")
        c.write("b", "n", b"x", "text/plain", "no-store")
        first = opener.requests[1].get_header("Content-type").partition("boundary=")[2]
        # Data that has the boundary of the last upload in it must not end this one early.
        data = b"\r\n--" + first.encode() + b"--\r\n"
        c.write("b", "n", data, "text/plain", "no-store")
        self.assertEqual(parse_multipart(opener.requests[2])[1][1], data)

    def test_error(self):
        c, _ = client(token_json(), http_error(403, "Forbidden"))
        with self.assertRaises(OSError) as raised:
            c.write("bucket", "name", b"x", "text/plain", "no-store")
        self.assertIn("403", str(raised.exception))
        self.assertIn("bucket/name", str(raised.exception))
        self.assertNotIn(TOKEN, str(raised.exception))


class ListTest(unittest.TestCase):
    def test_list_follows_the_pages(self):
        pages = [
            json.dumps({"items": [{"name": "match/1/A.match.json"}], "nextPageToken": "t/1 +"}).encode(),
            json.dumps({"items": [{"name": "match/1/B.match.json"}]}).encode(),
        ]
        c, opener = client(token_json(), *pages)
        self.assertEqual(c.list("bucket", "match/1/Cote d'"), ["match/1/A.match.json", "match/1/B.match.json"])
        first, second = opener.requests[1:]
        self.assertEqual(first.get_method(), "GET")
        self.assertEqual(
            first.full_url,
            "https://storage.googleapis.com/storage/v1/b/bucket/o"
            "?prefix=match%2F1%2FCote%20d%27&fields=items%28name%29%2CnextPageToken",
        )
        self.assertEqual(second.full_url, first.full_url + "&pageToken=t%2F1%20%2B")
        self.assertEqual(second.get_header("Authorization"), "Bearer " + TOKEN)

    def test_empty(self):
        c, _ = client(token_json(), b"{}")
        self.assertEqual(c.list("bucket", "match/"), [])

    def test_error(self):
        c, _ = client(token_json(), http_error(500, "Internal Server Error"))
        with self.assertRaises(OSError) as raised:
            c.list("bucket", "match/")
        self.assertIn("500", str(raised.exception))
        self.assertIn("bucket/match/", str(raised.exception))

    def test_not_json(self):
        c, _ = client(token_json(), b"<html>")
        with self.assertRaises(OSError):
            c.list("bucket", "match/")

    def test_endless_pages_end(self):
        page = json.dumps({"items": [{"name": "a"}], "nextPageToken": "again"}).encode()
        c, _ = client(token_json(), *[page] * (gcs.MAX_PAGES + 1))
        with self.assertRaises(OSError):
            c.list("bucket", "")


if __name__ == "__main__":
    unittest.main()
