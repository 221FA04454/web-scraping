"""Pydantic request and response schemas for Phase 3 PDF generation & templates APIs."""

import uuid
from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class PdfTemplateCreate(BaseModel):
    code: str = Field(min_length=2, max_length=64, pattern=r"^[a-z0-9_-]+$")
    name: str = Field(min_length=2, max_length=255)
    description: str | None = None
    version: str = Field(default="1.0.0", max_length=32)
    page_size: str = Field(default="A4", max_length=16)
    margin_top_mm: float = Field(default=20.0, ge=5.0, le=50.0)
    margin_bottom_mm: float = Field(default=20.0, ge=5.0, le=50.0)
    margin_left_mm: float = Field(default=18.0, ge=5.0, le=50.0)
    margin_right_mm: float = Field(default=18.0, ge=5.0, le=50.0)
    accent_color: str = Field(default="#0F172A", pattern=r"^#[0-9A-Fa-f]{6}$")
    header_text: str | None = Field(default=None, max_length=255)
    footer_text: str | None = Field(default=None, max_length=255)
    is_active: bool = True
    config_json: dict[str, Any] = Field(default_factory=dict)


class PdfTemplateUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=2, max_length=255)
    description: str | None = None
    version: str | None = Field(default=None, max_length=32)
    margin_top_mm: float | None = Field(default=None, ge=5.0, le=50.0)
    margin_bottom_mm: float | None = Field(default=None, ge=5.0, le=50.0)
    margin_left_mm: float | None = Field(default=None, ge=5.0, le=50.0)
    margin_right_mm: float | None = Field(default=None, ge=5.0, le=50.0)
    accent_color: str | None = Field(default=None, pattern=r"^#[0-9A-Fa-f]{6}$")
    header_text: str | None = Field(default=None, max_length=255)
    footer_text: str | None = Field(default=None, max_length=255)
    is_active: bool | None = None
    config_json: dict[str, Any] | None = None


class PdfTemplateResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    code: str
    name: str
    description: str | None
    version: str
    page_size: str
    margin_top_mm: float
    margin_bottom_mm: float
    margin_left_mm: float
    margin_right_mm: float
    accent_color: str
    header_text: str | None
    footer_text: str | None
    is_system: bool
    is_active: bool
    config_json: dict[str, Any]
    created_at: datetime
    updated_at: datetime


class PdfGenerateRequest(BaseModel):
    document_id: uuid.UUID
    document_version_id: uuid.UUID | None = None
    template_id: uuid.UUID | None = None
    template_code: str | None = None
    module_or_component: str | None = None


class PdfBatchGenerateRequest(BaseModel):
    document_ids: list[uuid.UUID] = Field(min_length=1, max_length=100)
    template_id: uuid.UUID | None = None
    template_code: str | None = None


class GeneratedPdfResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    artifact_type: str
    document_version_id: uuid.UUID | None
    job_id: uuid.UUID | None
    template_id: uuid.UUID | None
    template_version: str | None
    sap_product_category: str | None
    title: str
    storage_key: str
    file_name: str
    mime_type: str
    byte_size: int
    content_hash: str
    generation_number: int
    is_latest: bool
    metadata_json: dict[str, Any]
    created_at: datetime


class PdfStatisticsResponse(BaseModel):
    total_generated_pdfs: int
    pdfs_generated_today: int
    active_jobs: int
    failed_jobs: int
    total_pdf_bytes: int

