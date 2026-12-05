"""Storage for uploaded files (knowledge documents today, attachments later).

`get_storage()` returns the configured backend. Only a local folder exists so far (`STORAGE_DIR`);
an S3/R2 backend only needs the same three methods. Keys are relative paths such as
`<tenant_id>/knowledge/<document_id>/<file name>`, always built with `storage_key()`.
"""

import asyncio
import re
from functools import lru_cache
from pathlib import Path
from typing import Protocol

from app.config import get_settings

_UNSAFE = re.compile(r"[^\w.\- ]+", re.UNICODE)


class FileStorage(Protocol):
    async def save(self, key: str, data: bytes) -> None: ...
    async def read(self, key: str) -> bytes: ...
    async def delete(self, key: str) -> None: ...


def safe_filename(name: str) -> str:
    """A file name that is safe as one path segment: no separators, no `..`, at most 120 chars."""
    name = _UNSAFE.sub("_", Path(name.replace("\\", "/")).name).strip(" .")
    return name[-120:] or "file"


def storage_key(*parts: str) -> str:
    return "/".join(safe_filename(p) for p in parts)


class LocalFileStorage:
    def __init__(self, root: str | Path):
        self.root = Path(root).resolve()

    def _path(self, key: str) -> Path:
        path = (self.root / key).resolve()
        if not path.is_relative_to(self.root):  # keys come from storage_key(), but fail closed anyway
            raise ValueError(f"Storage key escapes the storage folder: {key!r}")
        return path

    async def save(self, key: str, data: bytes) -> None:
        path = self._path(key)

        def write() -> None:
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_name(path.name + ".part")
            tmp.write_bytes(data)
            tmp.replace(path)  # readers never see a half-written file

        await asyncio.to_thread(write)

    async def read(self, key: str) -> bytes:
        return await asyncio.to_thread(self._path(key).read_bytes)

    async def delete(self, key: str) -> None:
        await asyncio.to_thread(self._path(key).unlink, missing_ok=True)


@lru_cache
def get_storage() -> FileStorage:
    return LocalFileStorage(get_settings().storage_dir)
