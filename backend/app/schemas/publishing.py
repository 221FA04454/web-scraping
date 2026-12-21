"""Pydantic schemas for Sprint 4 topic-based PDF publishing."""

from datetime import datetime
import uuid
from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class EligibleDocPreview(BaseModel):
    document_id: uuid.UUID
    title: str
    document_type: str
    version_number: int
    acquisition_method: str | None = None
    topic_code: str


class ExcludedDocPreview(BaseModel):
    document_id: uuid.UUID
    title: str
    reason: str


class TopicEligibilityPreviewResponse(BaseModel):
    topic_id: uuid.UUID
    topic_code: str
    topic_name: str
    eligible_count: int
    excluded_count: int
    status: str  # "ready" | "no_approved_documents"
    eligible_documents: list[EligibleDocPreview] = Field(default_factory=list)
    excluded_documents: list[ExcludedDocPreview] = Field(default_factory=list)


class TopicPdfPublishRequest(BaseModel):
    product_id: uuid.UUID
    release_id: uuid.UUID
    topic_id: uuid.UUID
    subtopic_ids: list[uuid.UUID] = Field(default_factory=list)
    output_mode: str = Field(default="subtopic", pattern=r"^(subtopic|master|bulk)$")
    include_master: bool = False
    template_id: uuid.UUID | None = None
    template_code: str | None = None


class TopicPdfArtifactResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    artifact_type: str
    product_id: uuid.UUID | None
    release_id: uuid.UUID | None
    topic_id: uuid.UUID | None
    template_id: uuid.UUID | None
    template_version: str | None
    sap_product_category: str | None
    title: str
    file_name: str
    byte_size: int
    content_hash: str
    generation_number: int
    is_latest: bool
    metadata_json: dict[str, Any]
    created_at: datetime


class ArchiveCreateRequest(BaseModel):
    product_id: uuid.UUID
    release_id: uuid.UUID
    publishing_job_id: uuid.UUID | None = None
    artifact_ids: list[uuid.UUID] = Field(default_factory=list)
    topic_ids: list[uuid.UUID] = Field(default_factory=list)
    entire_release: bool = False
    title: str | None = Field(default=None, max_length=512)


class PublishedArchiveResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    product_id: uuid.UUID
    release_id: uuid.UUID
    publishing_job_id: uuid.UUID | None
    archive_job_id: uuid.UUID | None
    title: str
    file_name: str
    status: str
    included_artifact_ids: list[str]
    excluded_artifacts: list[dict[str, Any]]
    included_count: int
    failed_count: int
    byte_size: int
    content_hash: str
    error_message: str | None
    created_at: datetime
    updated_at: datetime

