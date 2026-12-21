"""Extraction models: extracted_contents, extracted_sections, and extracted_images."""

import uuid
from datetime import datetime
from typing import TYPE_CHECKING, Any

from sqlalchemy import (
    JSON,
    BigInteger,
    DateTime,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
    Uuid,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base, TimestampMixin, UUIDPrimaryKeyMixin, utc_now

if TYPE_CHECKING:
    from app.models.ingestion import DocumentVersion

JSONType = JSON().with_variant(JSONB(), "postgresql")


class ExtractedContent(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Normalized extracted content for a specific document version."""

    __tablename__ = "extracted_contents"
    __table_args__ = (
        UniqueConstraint("document_version_id", name="uq_extracted_contents_document_version_id"),
    )

    document_version_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("document_versions.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    extractor_name: Mapped[str] = mapped_column(String(128), nullable=False)
    extractor_version: Mapped[str] = mapped_column(String(64), nullable=False)
    language: Mapped[str | None] = mapped_column(String(32), nullable=True)
    title: Mapped[str | None] = mapped_column(String(512), nullable=True)
    summary: Mapped[str | None] = mapped_column(Text, nullable=True)
    full_text: Mapped[str] = mapped_column(Text, nullable=False, default="")
    word_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    char_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    metadata_json: Mapped[dict[str, Any]] = mapped_column(JSONType, nullable=False, default=dict)
    extracted_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=utc_now,
        nullable=False,
    )

    document_version: Mapped["DocumentVersion"] = relationship(back_populates="extracted_content")
    sections: Mapped[list["ExtractedSection"]] = relationship(
        back_populates="extracted_content",
        cascade="all, delete-orphan",
        order_by="ExtractedSection.section_order",
    )
    images: Mapped[list["ExtractedImage"]] = relationship(
        back_populates="extracted_content",
        cascade="all, delete-orphan",
        order_by="ExtractedImage.image_order",
    )


class ExtractedSection(UUIDPrimaryKeyMixin, Base):
    """Ordered hierarchical section extracted from a document version."""

    __tablename__ = "extracted_sections"
    __table_args__ = (
        UniqueConstraint(
            "extracted_content_id",
            "section_order",
            name="uq_extracted_sections_content_order",
        ),
    )

    extracted_content_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("extracted_contents.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    parent_section_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("extracted_sections.id", ondelete="SET NULL"),
        nullable=True,
    )
    section_order: Mapped[int] = mapped_column(Integer, nullable=False)
    heading_level: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    heading: Mapped[str] = mapped_column(String(512), nullable=False)
    anchor: Mapped[str | None] = mapped_column(String(255), nullable=True)
    content_text: Mapped[str] = mapped_column(Text, nullable=False, default="")
    page_number: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=utc_now,
        nullable=False,
    )

    extracted_content: Mapped["ExtractedContent"] = relationship(back_populates="sections")
    parent_section: Mapped["ExtractedSection | None"] = relationship(
        remote_side="ExtractedSection.id",
        back_populates="child_sections",
    )
    child_sections: Mapped[list["ExtractedSection"]] = relationship(
        back_populates="parent_section",
    )


class ExtractedImage(UUIDPrimaryKeyMixin, Base):
    """Image asset extracted from a document version and preserved in storage."""

    __tablename__ = "extracted_images"
    __table_args__ = (
        UniqueConstraint(
            "extracted_content_id",
            "image_order",
            name="uq_extracted_images_content_order",
        ),
    )

    extracted_content_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("extracted_contents.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    image_order: Mapped[int] = mapped_column(Integer, nullable=False)
    storage_key: Mapped[str] = mapped_column(String(1024), nullable=False)
    original_url: Mapped[str | None] = mapped_column(String(2048), nullable=True)
    alt_text: Mapped[str | None] = mapped_column(String(512), nullable=True)
    caption: Mapped[str | None] = mapped_column(Text, nullable=True)
    mime_type: Mapped[str] = mapped_column(String(128), nullable=False)
    width: Mapped[int | None] = mapped_column(Integer, nullable=True)
    height: Mapped[int | None] = mapped_column(Integer, nullable=True)
    byte_size: Mapped[int] = mapped_column(BigInteger, nullable=False)
    content_hash: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=utc_now,
        nullable=False,
    )

    extracted_content: Mapped["ExtractedContent"] = relationship(back_populates="images")

