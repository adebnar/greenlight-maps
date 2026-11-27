"""Where the serverless publisher keeps its files: a bucket, or a dictionary in tests."""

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
