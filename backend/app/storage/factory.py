"""Storage backend factory driven by centralized application settings."""

from app.core.config import Settings, get_settings
from app.core.exceptions import ConfigurationError
from app.storage.base import StorageBackend
from app.storage.local import LocalStorageBackend


def get_storage_backend(settings: Settings | None = None) -> StorageBackend:
    """Instantiate and return the configured StorageBackend."""
    cfg = settings or get_settings()

    if cfg.STORAGE_BACKEND == "local":
        return LocalStorageBackend(root_path=cfg.LOCAL_STORAGE_PATH)

    if cfg.STORAGE_BACKEND == "s3":
        from app.storage.s3 import S3StorageBackend

        if not cfg.S3_BUCKET_NAME:
            raise ConfigurationError("S3_BUCKET_NAME is required when STORAGE_BACKEND='s3'.")
        return S3StorageBackend(
            bucket_name=cfg.S3_BUCKET_NAME,
            region_name=cfg.S3_REGION,
            endpoint_url=cfg.S3_ENDPOINT_URL,
            access_key_id=cfg.S3_ACCESS_KEY_ID,
            secret_access_key=cfg.S3_SECRET_ACCESS_KEY,
            prefix=cfg.S3_PREFIX,
            use_ssl=cfg.S3_USE_SSL,
        )

    raise ConfigurationError(f"Unsupported STORAGE_BACKEND: {cfg.STORAGE_BACKEND}")

