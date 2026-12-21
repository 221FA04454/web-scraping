"""Tests for StorageBackend, LocalStorageBackend, S3StorageBackend, and factory."""

import io
from pathlib import Path

import pytest
from botocore.exceptions import ClientError

from app.core.config import Settings
from app.core.exceptions import InvalidStorageKeyError, StorageNotFoundError
from app.storage.factory import get_storage_backend
from app.storage.local import LocalStorageBackend
from app.storage.s3 import S3StorageBackend


class _StubS3Client:
    """Minimal in-memory boto3 S3 client stub for unit testing S3StorageBackend."""

    def __init__(self) -> None:
        self.objects: dict[tuple[str, str], dict[str, object]] = {}

    def put_object(self, *, Bucket: str, Key: str, Body: bytes, ContentType: str | None = None) -> dict:
        self.objects[(Bucket, Key)] = {"Body": Body, "ContentType": ContentType}
        return {}

    def get_object(self, *, Bucket: str, Key: str) -> dict:
        item = self.objects.get((Bucket, Key))
        if item is None:
            raise ClientError({"Error": {"Code": "NoSuchKey"}}, "GetObject")
        return {"Body": io.BytesIO(item["Body"])}  # type: ignore[arg-type]

    def head_object(self, *, Bucket: str, Key: str) -> dict:
        item = self.objects.get((Bucket, Key))
        if item is None:
            raise ClientError({"Error": {"Code": "404"}}, "HeadObject")
        body: bytes = item["Body"]  # type: ignore[assignment]
        return {"ContentLength": len(body), "ContentType": item.get("ContentType")}

    def delete_object(self, *, Bucket: str, Key: str) -> dict:
        self.objects.pop((Bucket, Key), None)
        return {}

    def head_bucket(self, *, Bucket: str) -> dict:
        return {}


def test_local_storage_crud_and_health(tmp_path: Path) -> None:
    """Verify LocalStorageBackend save, read, exists, metadata, delete, and health_check."""
    storage = LocalStorageBackend(root_path=tmp_path)
    healthy, detail = storage.health_check()
    assert healthy is True
    assert "ok" in detail

    payload = b"SAP S/4HANA documentation content"
    meta = storage.save("raw/doc-1/v1.html", payload, content_type="text/html")
    assert meta.key == "raw/doc-1/v1.html"
    assert meta.byte_size == len(payload)
    assert meta.content_hash is not None

    assert storage.exists("raw/doc-1/v1.html") is True
    assert storage.read("raw/doc-1/v1.html") == payload

    read_meta = storage.get_metadata("raw/doc-1/v1.html")
    assert read_meta.byte_size == len(payload)

    assert storage.delete("raw/doc-1/v1.html") is True
    assert storage.exists("raw/doc-1/v1.html") is False
    assert storage.delete("raw/doc-1/v1.html") is False

    with pytest.raises(StorageNotFoundError):
        storage.read("raw/doc-1/v1.html")


@pytest.mark.parametrize(
    "bad_key",
    ["", "   ", "../escape.txt", "a/../../escape.txt", "/abs/path.txt", "win\\path.txt"],
)
def test_local_storage_rejects_invalid_keys(tmp_path: Path, bad_key: str) -> None:
    """Verify path traversal and malformed keys are rejected."""
    storage = LocalStorageBackend(root_path=tmp_path)
    with pytest.raises(InvalidStorageKeyError):
        storage.save(bad_key, b"data")


def test_s3_storage_crud_with_stub_client() -> None:
    """Verify S3StorageBackend operations and prefix handling."""
    stub = _StubS3Client()
    storage = S3StorageBackend(
        bucket_name="sap-docs-test",
        prefix="v2-prefix",
        client=stub,
    )

    healthy, _ = storage.health_check()
    assert healthy is True

    meta = storage.save("artifacts/doc.pdf", b"%PDF-1.4", content_type="application/pdf")
    assert meta.key == "artifacts/doc.pdf"
    assert ("sap-docs-test", "v2-prefix/artifacts/doc.pdf") in stub.objects

    assert storage.exists("artifacts/doc.pdf") is True
    assert storage.read("artifacts/doc.pdf") == b"%PDF-1.4"

    head_meta = storage.get_metadata("artifacts/doc.pdf")
    assert head_meta.byte_size == 8
    assert head_meta.content_type == "application/pdf"

    assert storage.delete("artifacts/doc.pdf") is True
    assert storage.exists("artifacts/doc.pdf") is False

    with pytest.raises(StorageNotFoundError):
        storage.read("artifacts/doc.pdf")


def test_storage_factory_selects_configured_backend(tmp_path: Path) -> None:
    """Verify get_storage_backend returns LocalStorageBackend or S3StorageBackend."""
    local_cfg = Settings(_env_file=None, STORAGE_BACKEND="local", LOCAL_STORAGE_PATH=tmp_path)
    local_backend = get_storage_backend(local_cfg)
    assert isinstance(local_backend, LocalStorageBackend)

    s3_cfg = Settings(
        _env_file=None,
        STORAGE_BACKEND="s3",
        S3_BUCKET_NAME="my-bucket",
        S3_REGION="eu-central-1",
    )
    s3_backend = get_storage_backend(s3_cfg)
    assert isinstance(s3_backend, S3StorageBackend)
    assert s3_backend.bucket_name == "my-bucket"

