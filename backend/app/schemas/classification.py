"""Pydantic schemas for Sprint 3 SAP document classification, review, and version validation."""

from datetime import datetime
import uuid
from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class TopicMappingSummary(BaseModel):
    topic_id: uuid.UUID
    topic_code: str
    topic_name: str
    mapping_source: str
    confidence_score: float | None = None
    review_status: str
    is_verified: bool
    evidence_json: dict[str, Any] = Field(default_factory=dict)


class ClassificationReviewRequest(BaseModel):
    decision: str = Field(pattern=r"^(approved|rejected|changes_requested)$")
    reviewer_name: str = Field(min_length=1, max_length=255)
    approved_topic_ids: list[uuid.UUID] = Field(default_factory=list)
    comments: str | None = None


class ClassificationDocumentSummary(BaseModel):
    document_id: uuid.UUID
    title: str
    document_type: str
    sap_product_category: str | None
    product_id: uuid.UUID | None
    release_id: uuid.UUID | None
    analysis_status: str
    classification_method: str | None = None
    detected_module: str | None = None
    detected_release: str | None = None
    document_category: str | None = None
    overall_confidence: float | None = None
    review_status: str
    version_conflict_status: str
    version_conflict_details: str | None = None
    current_version_number: int | None = None
    user_selected_topics: list[TopicMappingSummary] = Field(default_factory=list)
    auto_detected_topics: list[TopicMappingSummary] = Field(default_factory=list)
    human_approved_topics: list[TopicMappingSummary] = Field(default_factory=list)
    analysis_json: dict[str, Any] = Field(default_factory=dict)


class ClassificationHistoryItem(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    classification_method: str
    classification_source: str
    confidence_score: float | None
    document_category: str | None
    is_active: bool
    notes: str | None
    created_at: datetime


class ClassificationDocumentDetail(ClassificationDocumentSummary):
    extracted_text_preview: str = ""
    classification_history: list[ClassificationHistoryItem] = Field(default_factory=list)


class ClassificationStatisticsResponse(BaseModel):
    awaiting_analysis: int
    analysis_completed: int
    awaiting_manual_review: int
    approved_mappings: int
    duplicate_documents: int
    version_conflicts: int

