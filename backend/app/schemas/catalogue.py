"""Pydantic schemas for Sprint 1 SAP Product Catalogue, Releases, Topics, and Source Registry."""

from datetime import datetime
import uuid

from pydantic import BaseModel, ConfigDict, Field


class SapProductCreate(BaseModel):
    code: str = Field(min_length=2, max_length=64, pattern=r"^[a-z0-9_-]+$")
    name: str = Field(min_length=2, max_length=255)
    description: str | None = None
    is_active: bool = True


class SapProductResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    code: str
    name: str
    description: str | None
    is_active: bool
    created_at: datetime
    updated_at: datetime


class SapReleaseCreate(BaseModel):
    code: str = Field(min_length=1, max_length=64)
    name: str = Field(min_length=2, max_length=255)
    release_year: int | None = Field(default=None, ge=1990, le=2100)
    is_default: bool = False
    is_active: bool = True


class SapReleaseResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    product_id: uuid.UUID
    code: str
    name: str
    release_year: int | None
    is_default: bool
    is_active: bool
    created_at: datetime
    updated_at: datetime


class SapTopicCreate(BaseModel):
    code: str = Field(min_length=2, max_length=128)
    name: str = Field(min_length=2, max_length=255)
    description: str | None = None
    parent_topic_id: uuid.UUID | None = None
    product_id: uuid.UUID | None = None
    release_id: uuid.UUID | None = None
    topic_type: str = "topic"
    sort_order: int = 0
    is_active: bool = True


class SapTopicResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    parent_topic_id: uuid.UUID | None
    product_id: uuid.UUID | None
    release_id: uuid.UUID | None
    code: str
    name: str
    topic_type: str
    sort_order: int
    description: str | None
    is_active: bool


class RegistrySourceResponse(BaseModel):
    id: uuid.UUID
    name: str
    base_url: str | None
    product_id: uuid.UUID | None
    sap_product_category: str
    source_type: str
    acquisition_method: str
    respect_robots_txt: bool
    access_status: str
    health_status: str
    last_validated_at: datetime | None
    last_collected_at: datetime | None
    last_error: str | None
    is_active: bool
    releases: list[str] = Field(default_factory=list)
    topics: list[str] = Field(default_factory=list)


class SourceAccessStatusResponse(BaseModel):
    source_id: uuid.UUID
    name: str
    base_url: str | None
    acquisition_method: str
    respect_robots_txt: bool
    access_status: str
    last_validated_at: datetime | None
    last_error: str | None
    restriction_note: str

