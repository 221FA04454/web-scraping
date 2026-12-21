"""Pydantic schemas for Sprint 2 topic-based collection workflow."""

from datetime import datetime
import uuid

from pydantic import BaseModel, ConfigDict, Field


class TopicCollectionStartRequest(BaseModel):
    product_id: uuid.UUID
    release_id: uuid.UUID
    topic_id: uuid.UUID
    subtopic_ids: list[uuid.UUID] = Field(default_factory=list)
    source_id: uuid.UUID
    urls: list[str] = Field(default_factory=list)
    max_depth: int | None = Field(default=None, ge=0, le=6)
    max_pages: int | None = Field(default=None, ge=1, le=500)


class CollectedDocumentResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    source_id: uuid.UUID
    product_id: uuid.UUID | None
    release_id: uuid.UUID | None
    topic_id: uuid.UUID | None
    acquisition_method: str | None
    title: str
    document_type: str
    sap_product_category: str | None
    extraction_status: str
    processing_status: str
    canonical_url: str | None
    topic_codes: list[str] = Field(default_factory=list)
    user_selected_topics: list[str] = Field(default_factory=list)
    auto_detected_topics: list[str] = Field(default_factory=list)
    human_approved_topics: list[str] = Field(default_factory=list)
    updated_at: datetime


class UploadCollectionResponse(BaseModel):
    document: CollectedDocumentResponse
    job_id: uuid.UUID
    is_duplicate: bool
    version_number: int

