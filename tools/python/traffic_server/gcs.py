"""The little of Google Cloud Storage the traffic server needs, over its JSON API with urllib.

It runs where Google provides a metadata server (Cloud Run, Compute Engine), as the service account
of the machine; elsewhere the access token comes from a function. No message and no log has the
access token in it.
"""

import http.client
import json
import secrets
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Callable, Dict, List, Optional

API_URL = "https://storage.googleapis.com/storage/v1"
UPLOAD_URL = "https://storage.googleapis.com/upload/storage/v1"
TOKEN_URL = "http://metadata.google.internal/computeMetadata/v1/instance/service-accounts/default/token"

TIMEOUT_S = 15
# The metadata server is on the machine: it answers at once or not at all.
TOKEN_TIMEOUT_S = 5
# A token is asked for again this long before it expires: one that expires on the way is of no use.
TOKEN_MARGIN_S = 60
# A token of a token source does not say how long it lasts; it is asked for again after this long.
TOKEN_SOURCE_LIFETIME_S = 600
# A match file is a few megabytes; anything much larger is not ours.
MAX_READ = 64 << 20
# Of a listing. A thousand names come in a page.
MAX_PAGES = 100
_MAX_ERROR_TEXT = 200


def _quote(s: str) -> str:
    """For a path segment and for a query value: an object name is one segment, slashes included."""
    return urllib.parse.quote(s, safe="")


def _error_text(e: urllib.error.HTTPError) -> str:
    """What Google says about the failure, e.g. which permission is missing."""
    try:
        body = e.read(4096)
    except Exception:
        return ""
    try:
        text = json.loads(body)["error"]["message"]
    except (ValueError, KeyError, TypeError):
        return ""
    return str(text)[:_MAX_ERROR_TEXT]


class Client:
    def __init__(
        self,
        opener: Callable[..., Any] = urllib.request.urlopen,
        clock: Callable[[], float] = time.monotonic,
        token_source: Optional[Callable[[], str]] = None,
    ):
        """|opener| stands for urllib.request.urlopen in tests. |token_source| returns an access token,
        for where there is no metadata server.
        """
        self._opener = opener
        self._clock = clock
        self._token_source = token_source
        self._token: Optional[str] = None
        self._token_until = 0.0

    def _open(self, request: urllib.request.Request, what: str, timeout: float, max_size: int) -> Optional[bytes]:
        """The body of the answer, or None for 404. Every failure is an OSError that names |what|.

        The errors of urllib are not passed on, not even as the cause: all that is known is in the message.
        """
        try:
            with self._opener(request, timeout=timeout) as response:
                data = response.read(max_size + 1)
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return None
            if e.code == 401:
                self._token = None
            raise OSError(f"{what}: HTTP {e.code} {e.reason} {_error_text(e)}".rstrip()) from None
        except (OSError, http.client.HTTPException) as e:
            # Among them a connection that broke in the middle, which is not an OSError by itself.
            raise OSError(f"{what}: {type(e).__name__}: {e}") from None
        if len(data) > max_size:
            raise ValueError(f"{what} is larger than {max_size} bytes")
        return data

    def _access_token(self) -> str:
        if self._token_source is not None:
            if self._token is None or self._clock() >= self._token_until:
                try:
                    token = self._token_source()
                except Exception:
                    token = None
                if not isinstance(token, str) or not token:
                    # Not what the source said: it may have the token in it.
                    raise OSError("Access token of the token source: none")
                self._token = token
                self._token_until = self._clock() + TOKEN_SOURCE_LIFETIME_S
            return self._token
        if self._token is None or self._clock() >= self._token_until:
            request = urllib.request.Request(TOKEN_URL, headers={"Metadata-Flavor": "Google"})
            what = "Access token of the metadata server"
            data = self._open(request, what, TOKEN_TIMEOUT_S, 1 << 16)
            try:
                answer = json.loads(data or b"")
                token, expires_in = answer["access_token"], float(answer["expires_in"])
                if not isinstance(token, str) or not token:
                    raise ValueError
            except (ValueError, KeyError, TypeError):
                # Not the answer itself: it may have the token in it.
                raise OSError(f"{what}: not the expected answer") from None
            self._token = token
            self._token_until = self._clock() + expires_in - TOKEN_MARGIN_S
        return self._token

    def _call(self, url: str, what: str, max_size: int, data: Optional[bytes] = None, content_type: Optional[str] = None) -> Optional[bytes]:
        headers = {"Authorization": "Bearer " + self._access_token()}
        if content_type:
            headers["Content-Type"] = content_type
        # With data it is a POST.
        return self._open(urllib.request.Request(url, data=data, headers=headers), what, TIMEOUT_S, max_size)

    def read(self, bucket: str, name: str, max_size: int = MAX_READ) -> Optional[bytes]:
        """The content of the object, or None if there is no such object."""
        url = f"{API_URL}/b/{_quote(bucket)}/o/{_quote(name)}?alt=media"
        return self._call(url, f"Reading {bucket}/{name}", max_size)

    def write(self, bucket: str, name: str, data: bytes, content_type: str, cache_control: str) -> None:
        """Creates or replaces the object, in one step for those who read it.

        Content and metadata go in one request. Otherwise a public object would for a moment have the
        default caching, one hour, and whoever fetched it then would keep it that long.
        """
        boundary = secrets.token_hex(16)
        while boundary.encode() in data:
            boundary = secrets.token_hex(16)
        metadata = json.dumps({"name": name, "contentType": content_type, "cacheControl": cache_control})
        body = b"".join(
            (
                f"--{boundary}\r\nContent-Type: application/json; charset=UTF-8\r\n\r\n{metadata}\r\n".encode(),
                f"--{boundary}\r\nContent-Type: {content_type}\r\n\r\n".encode(),
                data,
                f"\r\n--{boundary}--\r\n".encode(),
            )
        )
        url = f"{UPLOAD_URL}/b/{_quote(bucket)}/o?uploadType=multipart"
        what = f"Writing {bucket}/{name}"
        if self._call(url, what, 1 << 20, body, f"multipart/related; boundary={boundary}") is None:
            raise OSError(f"{what}: HTTP 404, no such bucket")

    def list(self, bucket: str, prefix: str) -> List[str]:
        """The names of the objects that begin with |prefix|."""
        what = f"Listing {bucket}/{prefix}"
        first = f"{API_URL}/b/{_quote(bucket)}/o?prefix={_quote(prefix)}&fields={_quote('items(name),nextPageToken')}"
        names: List[str] = []
        url = first
        for _ in range(MAX_PAGES):
            data = self._call(url, what, MAX_READ)
            if data is None:
                raise OSError(f"{what}: HTTP 404, no such bucket")
            try:
                page: Dict[str, Any] = json.loads(data)
                names.extend(item["name"] for item in page.get("items", []))
                token = page.get("nextPageToken")
            except (ValueError, KeyError, TypeError, AttributeError):
                raise OSError(f"{what}: not the expected answer") from None
            if not token:
                return names
            url = f"{first}&pageToken={_quote(str(token))}"
        raise OSError(f"{what}: more than {MAX_PAGES} pages")
