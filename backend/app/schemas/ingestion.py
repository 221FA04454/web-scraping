"""Pydantic request and response schemas for Phase 2 APIs."""

import uuid
from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from app.models.enums import SapProductCategory, SourceType


class SourceCreate(BaseModel):
    name: str = Field(min_length=1, max_length=255)
    source_type: SourceType = SourceType.URL
    sap_product_category: SapProductCategory = SapProductCategory.OTHER
    base_url: str = Field(min_length=1, max_length=2048)
    description: str | None = None
    is_active: bool = True
    respect_robots_txt: bool = True
    max_depth: int = Field(default=2, ge=0, le=6)
    max_pages: int = Field(default=100, ge=1, le=2000)
    crawl_frequency_minutes: int | None = Field(default=None, ge=5)
    allowed_domains: list[str] = Field(default_factory=list)


class SourceUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=255)
    sap_product_category: SapProductCategory | None = None
    base_url: str | None = Field(default=None, min_length=1, max_length=2048)
    description: str | None = None
    is_active: bool | None = None
    respect_robots_txt: bool | None = None
    max_depth: int | None = Field(default=None, ge=0, le=6)
    max_pages: int | None = Field(default=None, ge=1, le=2000)
    crawl_frequency_minutes: int | None = Field(default=None, ge=5)
    allowed_domains: list[str] | None = None


class SourceResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    name: str
    source_type: str
    sap_product_category: str
    base_url: str | None
    description: str | None
    is_active: bool
    respect_robots_txt: bool
    max_depth: int
    max_pages: int
    crawl_frequency_minutes: int | None
    allowed_domains: list[str]
    last_crawled_at: datetime | None
    health_status: str
    last_error: str | None
    created_at: datetime
    updated_at: datetime


class DiscoveryStartRequest(BaseModel):
    source_id: uuid.UUID
    max_depth: int | None = Field(default=None, ge=0, le=6)
    max_pages: int | None = Field(default=None, ge=1, le=2000)
    include_sitemap: bool = True
    auto_ingest: bool = False


class IngestionStartRequest(BaseModel):
    source_id: uuid.UUID
    url: str | None = None
    urls: list[str] = Field(default_factory=list)
    ingest_pending: bool = False
    limit: int = Field(default=50, ge=1, le=500)


class ProcessingHistoryResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    stage: str
    status: str
    outcome: str | None
    message: str
    created_at: datetime


class JobResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    document_id: uuid.UUID | None
    document_version_id: uuid.UUID | None
    job_type: str
    celery_task_id: str | None
    status: str
    current_stage: str
    outcome: str | None
    attempt_count: int
    max_attempts: int
    error_code: str | None
    error_message: str | None
    payload_json: dict[str, Any]
    started_at: datetime | None
    completed_at: datetime | None
    created_at: datetime
    updated_at: datetime


class JobDetailResponse(JobResponse):
    history_entries: list[ProcessingHistoryResponse] = Field(default_factory=list)


class DiscoveredUrlResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    source_id: uuid.UUID
    url: str
    normalized_url: str
    depth: int
    discovery_method: str
    status: str
    document_id: uuid.UUID | None
    last_error: str | None
    created_at: datetime


class DocumentVersionResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    document_id: uuid.UUID
    version_number: int
    content_hash: str
    content_fingerprint: str | None
    raw_storage_key: str
    mime_type: str
    byte_size: int
    source_url: str | None
    etag: str | None
    last_modified: str | None
    published_at: datetime | None
    downloaded_at: datetime | None
    created_at: datetime


class DocumentResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    source_id: uuid.UUID
    canonical_url: str | None
    original_url: str | None
    title: str
    document_type: str
    sap_product_category: str | None
    language: str | None
    current_version_id: uuid.UUID | None
    status: str
    extraction_status: str
    processing_status: str
    last_error: str | None
    created_at: datetime
    updated_at: datetime


class ExtractedSectionResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    section_order: int
    heading_level: int
    heading: str
    anchor: str | None
    content_text: str
    page_number: int | None


class DocumentContentResponse(BaseModel):
    document_id: uuid.UUID
    version_id: uuid.UUID
    extractor_name: str
    extractor_version: str
    title: str | None
    language: str | None
    summary: str | None
    full_text: str
    word_count: int
    char_count: int
    metadata_json: dict[str, Any]
    extracted_at: datetime
    sections: list[ExtractedSectionResponse] = Field(default_factory=list)


class IngestionStatisticsResponse(BaseModel):
    total_sources: int
    active_sources: int
    total_discovered_urls: int
    total_documents: int
    processed_documents: int
    failed_documents: int
    duplicate_events: int
    queued_jobs: int
    running_jobs: int
    failed_jobs: int
    completed_jobs: int
    total_storage_bytes: int

