"""Where the serverless publisher keeps its files: a bucket, a directory, or a dictionary in tests."""

import os
import tempfile
from typing import Dict, List, Optional, Protocol, Tuple

from traffic_server import gcs


class Store(Protocol):
    """Objects by name. Every failure is an OSError; a write replaces the object in one step."""

    def read(self, name: str) -> Optional[bytes]:
        """None if there is no such object."""
        ...

    def write(self, name: str, data: bytes, content_type: str, cache_control: str) -> None: ...

    def list(self, prefix: str) -> List[str]: ...


class GcsStore:
    """One bucket of Google Cloud Storage."""

    def __init__(self, client: gcs.Client, bucket: str):
        self._client = client
        self._bucket = bucket

    def read(self, name: str) -> Optional[bytes]:
        return self._client.read(self._bucket, name)

    def write(self, name: str, data: bytes, content_type: str, cache_control: str) -> None:
        self._client.write(self._bucket, name, data, content_type, cache_control)

    def list(self, prefix: str) -> List[str]:
        return self._client.list(self._bucket, prefix)


class DirStore:
    """A directory, for a run without a bucket. Content type and cache control are not kept."""

    def __init__(self, path: str):
        self._path = os.path.abspath(path)

    def _file(self, name: str) -> str:
        parts = name.split("/")
        if not name or name.startswith("/") or any(p in ("", ".", "..") for p in parts):
            raise OSError(f"Not an object name: {name!r}")
        return os.path.join(self._path, *parts)

    def read(self, name: str) -> Optional[bytes]:
        try:
            with open(self._file(name), "rb") as f:
                return f.read()
        except FileNotFoundError:
            return None

    def write(self, name: str, data: bytes, content_type: str, cache_control: str) -> None:
        path = self._file(name)
        directory = os.path.dirname(path)
        os.makedirs(directory, exist_ok=True)
        fd, temporary = tempfile.mkstemp(dir=directory, prefix=".tmp-")
        try:
            with os.fdopen(fd, "wb") as f:
                f.write(data)
            os.replace(temporary, path)
        except BaseException:
            try:
                os.unlink(temporary)
            except OSError:
                pass
            raise

    def list(self, prefix: str) -> List[str]:
        names = []
        for root, _, files in os.walk(self._path):
            for f in files:
                if not f.startswith(".tmp-"):
                    names.append(os.path.relpath(os.path.join(root, f), self._path).replace(os.sep, "/"))
        return sorted(n for n in names if n.startswith(prefix))


class MemoryStore:
    """For tests."""

    def __init__(self) -> None:
        self.objects: Dict[str, bytes] = {}
        # (content type, cache control) by name.
        self.metadata: Dict[str, Tuple[str, str]] = {}
        # The names, in the order they were written.
        self.writes: List[str] = []

    def read(self, name: str) -> Optional[bytes]:
        return self.objects.get(name)

    def write(self, name: str, data: bytes, content_type: str, cache_control: str) -> None:
        self.objects[name] = bytes(data)
        self.metadata[name] = (content_type, cache_control)
        self.writes.append(name)

    def list(self, prefix: str) -> List[str]:
        return sorted(name for name in self.objects if name.startswith(prefix))
