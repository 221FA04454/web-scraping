"""Centralized environment-driven application configuration."""

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field, computed_field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Application settings loaded from environment variables and optional .env file."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=True,
        extra="ignore",
    )

    # Application
    APP_NAME: str = "Universal SAP Documentation Scraper v2"
    APP_ENV: Literal["development", "test", "staging", "production"] = "development"
    DEBUG: bool = False
    LOG_LEVEL: str = "INFO"
    API_V1_PREFIX: str = "/api/v1"
    CORS_ORIGINS: list[str] = Field(
        default_factory=lambda: [
            "http://localhost:5174",
            "http://localhost:5173",
            "http://localhost:3000",
        ]
    )

    # PostgreSQL Database
    POSTGRES_HOST: str = "localhost"
    POSTGRES_PORT: int = 5432
    POSTGRES_DB: str = "sap_scraper_v2"
    POSTGRES_USER: str = "sap_scraper"
    POSTGRES_PASSWORD: str = ""
    DATABASE_URL: str | None = None
    DB_ECHO: bool = False
    DB_POOL_SIZE: int = 5
    DB_MAX_OVERFLOW: int = 10

    # Redis & Celery
    REDIS_HOST: str = "localhost"
    REDIS_PORT: int = 6379
    REDIS_DB: int = 0
    REDIS_URL: str | None = None
    CELERY_BROKER_URL: str | None = None
    CELERY_RESULT_BACKEND: str | None = None

    # Storage
    STORAGE_BACKEND: Literal["local", "s3"] = "local"
    LOCAL_STORAGE_PATH: Path = Path("./data/storage")

    # S3-Compatible Storage
    S3_ENDPOINT_URL: str | None = None
    S3_REGION: str = "us-east-1"
    S3_BUCKET_NAME: str = ""
    S3_ACCESS_KEY_ID: str | None = None
    S3_SECRET_ACCESS_KEY: str | None = None
    S3_PREFIX: str = ""
    S3_USE_SSL: bool = True

    # Crawling & Ingestion Defaults (Phase 2+)
    RESPECT_ROBOTS_TXT: bool = True
    USER_AGENT: str = "UniversalSAPDocScraper/2.0"
    MAX_DOWNLOAD_BYTES: int = 26_214_400  # 25 MiB
    DOWNLOAD_TIMEOUT_SECONDS: float = 30.0
    CRAWL_DELAY_SECONDS: float = 0.5
    DEFAULT_MAX_CRAWL_DEPTH: int = 2
    DEFAULT_MAX_CRAWL_PAGES: int = 100
    MAX_REDIRECTS: int = 5
    API_KEY: str | None = None

    @computed_field
    @property
    def sqlalchemy_database_uri(self) -> str:
        """Return the effective SQLAlchemy database URI."""
        if self.DATABASE_URL:
            return self.DATABASE_URL
        auth = self.POSTGRES_USER
        if self.POSTGRES_PASSWORD:
            auth = f"{self.POSTGRES_USER}:{self.POSTGRES_PASSWORD}"
        return (
            f"postgresql+psycopg://{auth}"
            f"@{self.POSTGRES_HOST}:{self.POSTGRES_PORT}/{self.POSTGRES_DB}"
        )

    @computed_field
    @property
    def effective_redis_url(self) -> str:
        """Return the effective Redis connection URL."""
        if self.REDIS_URL:
            return self.REDIS_URL
        return f"redis://{self.REDIS_HOST}:{self.REDIS_PORT}/{self.REDIS_DB}"

    @computed_field
    @property
    def effective_celery_broker_url(self) -> str:
        """Return the effective Celery broker URL."""
        return self.CELERY_BROKER_URL or self.effective_redis_url

    @computed_field
    @property
    def effective_celery_result_backend(self) -> str:
        """Return the effective Celery result backend URL."""
        if self.CELERY_RESULT_BACKEND:
            return self.CELERY_RESULT_BACKEND
        return f"redis://{self.REDIS_HOST}:{self.REDIS_PORT}/{self.REDIS_DB + 1}"

    @model_validator(mode="after")
    def validate_storage_configuration(self) -> "Settings":
        """Validate storage-specific required settings."""
        if self.STORAGE_BACKEND == "s3" and not self.S3_BUCKET_NAME.strip():
            raise ValueError("S3_BUCKET_NAME must be set when STORAGE_BACKEND='s3'.")
        return self


@lru_cache
def get_settings() -> Settings:
    """Return cached Settings instance."""
    return Settings()

