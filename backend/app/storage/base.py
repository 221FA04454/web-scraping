"""Abstract storage backend interface and key normalization utilities."""

import hashlib
from abc import ABC, abstractmethod
from dataclasses import dataclass
from pathlib import PurePosixPath

from app.core.exceptions import InvalidStorageKeyError


@dataclass(frozen=True, slots=True)
class StoredObjectMetadata:
    """Metadata describing a stored binary object."""

    key: str
    byte_size: int
    content_hash: str | None = None
    content_type: str | None = None


def normalize_storage_key(key: str) -> str:
    """Validate and normalize a relative POSIX storage key, preventing path traversal."""
    if not key or not key.strip():
        raise InvalidStorageKeyError(key)
    if "\x00" in key or "\\" in key or key.startswith("/"):
        raise InvalidStorageKeyError(key)

    parts = PurePosixPath(key).parts
    if any(part in ("", ".", "..") for part in parts):
        raise InvalidStorageKeyError(key)

    return "/".join(parts)


def compute_sha256(data: bytes) -> str:
    """Compute hex-encoded SHA-256 digest of bytes."""
    return hashlib.sha256(data).hexdigest()


class StorageBackend(ABC):
    """Abstract interface for document and artifact binary storage."""

    backend_name: str = "abstract"

    @abstractmethod
    def save(
        self,
        key: str,
        data: bytes,
        *,
        content_type: str | None = None,
    ) -> StoredObjectMetadata:
        """Persist bytes at the given storage key and return metadata."""

    @abstractmethod
    def read(self, key: str) -> bytes:
        """Read and return raw bytes for the given storage key."""

    @abstractmethod
    def exists(self, key: str) -> bool:
        """Return True if an object exists at the given storage key."""

    @abstractmethod
    def delete(self, key: str) -> bool:
        """Delete the object at the given key. Returns True if deleted, False if absent."""

    @abstractmethod
    def get_metadata(self, key: str) -> StoredObjectMetadata:
        """Return metadata for an existing object or raise StorageNotFoundError."""

    @abstractmethod
    def health_check(self) -> tuple[bool, str]:
        """Verify storage backend availability and permissions."""

