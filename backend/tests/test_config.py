"""Tests for centralized configuration."""

from pathlib import Path

import pytest
from pydantic import ValidationError

from app.core.config import Settings


def test_default_settings_build_expected_uris() -> None:
    """Verify default PostgreSQL and Redis URI construction."""
    settings = Settings(
        _env_file=None,
        POSTGRES_HOST="db.internal",
        POSTGRES_PORT=5433,
        POSTGRES_DB="sap_v2",
        POSTGRES_USER="sap_user",
        POSTGRES_PASSWORD="secret_value",
        REDIS_HOST="redis.internal",
        REDIS_PORT=6380,
        REDIS_DB=2,
    )
    assert (
        settings.sqlalchemy_database_uri
        == "postgresql+psycopg://sap_user:secret_value@db.internal:5433/sap_v2"
    )
    assert settings.effective_redis_url == "redis://redis.internal:6380/2"
    assert settings.effective_celery_broker_url == "redis://redis.internal:6380/2"
    assert settings.effective_celery_result_backend == "redis://redis.internal:6380/3"
    assert settings.STORAGE_BACKEND == "local"
    assert isinstance(settings.LOCAL_STORAGE_PATH, Path)


def test_explicit_database_url_overrides_components() -> None:
    """Verify DATABASE_URL takes precedence over component settings."""
    settings = Settings(
        _env_file=None,
        DATABASE_URL="postgresql+psycopg://custom:pass@localhost:5432/custom_db",
    )
    assert (
        settings.sqlalchemy_database_uri
        == "postgresql+psycopg://custom:pass@localhost:5432/custom_db"
    )


def test_s3_backend_requires_bucket_name() -> None:
    """Verify selecting STORAGE_BACKEND='s3' without S3_BUCKET_NAME raises ValidationError."""
    with pytest.raises(ValidationError, match="S3_BUCKET_NAME"):
        Settings(_env_file=None, STORAGE_BACKEND="s3", S3_BUCKET_NAME="")

