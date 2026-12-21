"""Local filesystem storage backend implementation."""

import logging
import os
import tempfile
from pathlib import Path

from app.core.exceptions import StorageError, StorageNotFoundError
from app.storage.base import (
    StorageBackend,
    StoredObjectMetadata,
    compute_sha256,
    normalize_storage_key,
)

logger = logging.getLogger(__name__)


class LocalStorageBackend(StorageBackend):
    """Stores objects on the local filesystem under a configured root directory."""

    backend_name = "local"

    def __init__(self, root_path: Path | str) -> None:
        self.root_path = Path(root_path).resolve()
        self.root_path.mkdir(parents=True, exist_ok=True)

    def _resolve_path(self, key: str) -> tuple[str, Path]:
        normalized = normalize_storage_key(key)
        target = (self.root_path / normalized).resolve()
        if self.root_path != target and self.root_path not in target.parents:
            raise StorageError(f"Resolved path escapes storage root: {key}")
        return normalized, target

    def save(
        self,
        key: str,
        data: bytes,
        *,
        content_type: str | None = None,
    ) -> StoredObjectMetadata:
        normalized, target = self._resolve_path(key)
        target.parent.mkdir(parents=True, exist_ok=True)

        tmp_path: Path | None = None
        try:
            with tempfile.NamedTemporaryFile(
                dir=target.parent,
                prefix=".tmp_",
                delete=False,
            ) as tmp_file:
                tmp_file.write(data)
                tmp_file.flush()
                os.fsync(tmp_file.fileno())
                tmp_path = Path(tmp_file.name)
            os.replace(tmp_path, target)
        except OSError as exc:
            if tmp_path is not None and tmp_path.exists():
                tmp_path.unlink(missing_ok=True)
            raise StorageError(f"Failed to write object '{normalized}': {exc}") from exc

        return StoredObjectMetadata(
            key=normalized,
            byte_size=len(data),
            content_hash=compute_sha256(data),
            content_type=content_type,
        )

    def read(self, key: str) -> bytes:
        normalized, target = self._resolve_path(key)
        if not target.is_file():
            raise StorageNotFoundError(normalized)
        try:
            return target.read_bytes()
        except OSError as exc:
            raise StorageError(f"Failed to read object '{normalized}': {exc}") from exc

    def exists(self, key: str) -> bool:
        _, target = self._resolve_path(key)
        return target.is_file()

    def delete(self, key: str) -> bool:
        normalized, target = self._resolve_path(key)
        if not target.is_file():
            return False
        try:
            target.unlink()
            return True
        except OSError as exc:
            raise StorageError(f"Failed to delete object '{normalized}': {exc}") from exc

    def get_metadata(self, key: str) -> StoredObjectMetadata:
        normalized, target = self._resolve_path(key)
        if not target.is_file():
            raise StorageNotFoundError(normalized)
        data = self.read(normalized)
        return StoredObjectMetadata(
            key=normalized,
            byte_size=target.stat().st_size,
            content_hash=compute_sha256(data),
            content_type=None,
        )

    def health_check(self) -> tuple[bool, str]:
        try:
            self.root_path.mkdir(parents=True, exist_ok=True)
            probe_file = self.root_path / ".healthcheck_probe"
            probe_file.write_bytes(b"ok")
            probe_file.unlink(missing_ok=True)
            return True, f"ok ({self.root_path})"
        except Exception as exc:
            logger.warning("Local storage health check failed: %s", exc)
            return False, str(exc)

