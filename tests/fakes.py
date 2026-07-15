"""In-memory stand-ins for external services."""

import json
from pathlib import Path
from typing import BinaryIO


class InMemoryObjectStore:
    """Drop-in for storage.object_store.ObjectStore backed by a dict."""

    def __init__(self) -> None:
        self.blobs: dict[str, bytes] = {}

    def ensure_bucket(self) -> None:
        pass

    def upload_fileobj(self, fileobj: BinaryIO, key: str) -> None:
        self.blobs[key] = fileobj.read()

    def upload_file(self, path: Path, key: str) -> None:
        self.blobs[key] = path.read_bytes()

    def download_file(self, key: str, path: Path) -> None:
        path.write_bytes(self.blobs[key])

    def put_json(self, key: str, data: dict) -> None:
        self.blobs[key] = json.dumps(data).encode()

    def get_json(self, key: str) -> dict:
        return json.loads(self.blobs[key])

    def exists(self, key: str) -> bool:
        return key in self.blobs

    def healthy(self) -> bool:
        return True
