"""Optional S3-compatible object storage backend implementation."""

import logging
from typing import Any

import boto3
from botocore.exceptions import BotoCoreError, ClientError

from app.core.exceptions import StorageError, StorageNotFoundError
from app.storage.base import (
    StorageBackend,
    StoredObjectMetadata,
    compute_sha256,
    normalize_storage_key,
)

logger = logging.getLogger(__name__)


class S3StorageBackend(StorageBackend):
    """Stores objects in an S3-compatible bucket (AWS S3, MinIO, R2, etc.)."""

    backend_name = "s3"

    def __init__(
        self,
        *,
        bucket_name: str,
        region_name: str = "us-east-1",
        endpoint_url: str | None = None,
        access_key_id: str | None = None,
        secret_access_key: str | None = None,
        prefix: str = "",
        use_ssl: bool = True,
        client: Any | None = None,
    ) -> None:
        if not bucket_name.strip():
            raise ValueError("bucket_name is required for S3StorageBackend.")
        self.bucket_name = bucket_name
        self.prefix = prefix.strip("/")
        self._client = client or boto3.client(
            "s3",
            region_name=region_name,
            endpoint_url=endpoint_url or None,
            aws_access_key_id=access_key_id or None,
            aws_secret_access_key=secret_access_key or None,
            use_ssl=use_ssl,
        )

    def _object_key(self, key: str) -> tuple[str, str]:
        normalized = normalize_storage_key(key)
        full_key = f"{self.prefix}/{normalized}" if self.prefix else normalized
        return normalized, full_key

    def save(
        self,
        key: str,
        data: bytes,
        *,
        content_type: str | None = None,
    ) -> StoredObjectMetadata:
        normalized, full_key = self._object_key(key)
        put_kwargs: dict[str, Any] = {
            "Bucket": self.bucket_name,
            "Key": full_key,
            "Body": data,
        }
        if content_type:
            put_kwargs["ContentType"] = content_type

        try:
            self._client.put_object(**put_kwargs)
        except (ClientError, BotoCoreError) as exc:
            raise StorageError(f"Failed to put S3 object '{normalized}': {exc}") from exc

        return StoredObjectMetadata(
            key=normalized,
            byte_size=len(data),
            content_hash=compute_sha256(data),
            content_type=content_type,
        )

    def read(self, key: str) -> bytes:
        normalized, full_key = self._object_key(key)
        try:
            response = self._client.get_object(Bucket=self.bucket_name, Key=full_key)
            return response["Body"].read()
        except ClientError as exc:
            error_code = exc.response.get("Error", {}).get("Code", "")
            if error_code in {"404", "NoSuchKey", "NotFound"}:
                raise StorageNotFoundError(normalized) from exc
            raise StorageError(f"Failed to read S3 object '{normalized}': {exc}") from exc
        except BotoCoreError as exc:
            raise StorageError(f"Failed to read S3 object '{normalized}': {exc}") from exc

    def exists(self, key: str) -> bool:
        normalized, full_key = self._object_key(key)
        try:
            self._client.head_object(Bucket=self.bucket_name, Key=full_key)
            return True
        except ClientError as exc:
            error_code = exc.response.get("Error", {}).get("Code", "")
            if error_code in {"404", "NoSuchKey", "NotFound"}:
                return False
            raise StorageError(f"Failed to check S3 object '{normalized}': {exc}") from exc
        except BotoCoreError as exc:
            raise StorageError(f"Failed to check S3 object '{normalized}': {exc}") from exc

    def delete(self, key: str) -> bool:
        normalized, full_key = self._object_key(key)
        if not self.exists(normalized):
            return False
        try:
            self._client.delete_object(Bucket=self.bucket_name, Key=full_key)
            return True
        except (ClientError, BotoCoreError) as exc:
            raise StorageError(f"Failed to delete S3 object '{normalized}': {exc}") from exc

    def get_metadata(self, key: str) -> StoredObjectMetadata:
        normalized, full_key = self._object_key(key)
        try:
            response = self._client.head_object(Bucket=self.bucket_name, Key=full_key)
        except ClientError as exc:
            error_code = exc.response.get("Error", {}).get("Code", "")
            if error_code in {"404", "NoSuchKey", "NotFound"}:
                raise StorageNotFoundError(normalized) from exc
            raise StorageError(f"Failed to stat S3 object '{normalized}': {exc}") from exc
        except BotoCoreError as exc:
            raise StorageError(f"Failed to stat S3 object '{normalized}': {exc}") from exc

        return StoredObjectMetadata(
            key=normalized,
            byte_size=int(response.get("ContentLength", 0)),
            content_hash=None,
            content_type=response.get("ContentType"),
        )

    def health_check(self) -> tuple[bool, str]:
        try:
            self._client.head_bucket(Bucket=self.bucket_name)
            return True, f"ok (s3://{self.bucket_name})"
        except Exception as exc:
            logger.warning("S3 storage health check failed: %s", exc)
            return False, str(exc)

