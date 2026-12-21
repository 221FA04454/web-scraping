"""Artifact models: generated_artifacts and artifact_document_versions."""

import uuid
from datetime import datetime
from typing import TYPE_CHECKING, Any

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    Uuid,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base, TimestampMixin, UUIDPrimaryKeyMixin, utc_now
from app.models.enums import ArtifactType

if TYPE_CHECKING:
    from app.models.ingestion import DocumentVersion
    from app.models.processing import ProcessingJob
    from app.models.review import ReviewRecord

JSONType = JSON().with_variant(JSONB(), "postgresql")


class PdfTemplate(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Configurable SAP documentation PDF template definition."""

    __tablename__ = "pdf_templates"

    code: Mapped[str] = mapped_column(String(64), nullable=False, unique=True, index=True)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    version: Mapped[str] = mapped_column(String(32), nullable=False, default="1.0.0")
    page_size: Mapped[str] = mapped_column(String(16), nullable=False, default="A4")
    margin_top_mm: Mapped[float] = mapped_column(Float, nullable=False, default=20.0)
    margin_bottom_mm: Mapped[float] = mapped_column(Float, nullable=False, default=20.0)
    margin_left_mm: Mapped[float] = mapped_column(Float, nullable=False, default=18.0)
    margin_right_mm: Mapped[float] = mapped_column(Float, nullable=False, default=18.0)
    accent_color: Mapped[str] = mapped_column(String(16), nullable=False, default="#0F172A")
    header_text: Mapped[str | None] = mapped_column(String(255), nullable=True)
    footer_text: Mapped[str | None] = mapped_column(String(255), nullable=True)
    is_system: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    config_json: Mapped[dict[str, Any]] = mapped_column(JSONType, nullable=False, default=dict)

    generated_artifacts: Mapped[list["GeneratedArtifact"]] = relationship(
        back_populates="template",
    )


class GeneratedArtifact(UUIDPrimaryKeyMixin, Base):
    """Generated PDF artifact supporting multiple generations and transactional latest selection."""

    __tablename__ = "generated_artifacts"
    __table_args__ = (
        Index(
            "uq_generated_artifacts_latest_single",
            "document_version_id",
            "artifact_type",
            unique=True,
            postgresql_where=text("is_latest IS TRUE AND document_version_id IS NOT NULL"),
            sqlite_where=text("is_latest = 1 AND document_version_id IS NOT NULL"),
        ),
        Index(
            "uq_generated_artifacts_version_type_gen",
            "document_version_id",
            "artifact_type",
            "generation_number",
            unique=True,
            postgresql_where=text("document_version_id IS NOT NULL"),
            sqlite_where=text("document_version_id IS NOT NULL"),
        ),
    )

    artifact_type: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default=ArtifactType.SINGLE_PDF.value,
        index=True,
    )
    document_version_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("document_versions.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    job_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("processing_jobs.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    template_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("pdf_templates.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    product_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("sap_products.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    release_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("sap_releases.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    topic_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("sap_topics.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    template_version: Mapped[str | None] = mapped_column(String(32), nullable=True)
    sap_product_category: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    title: Mapped[str] = mapped_column(String(512), nullable=False)
    storage_key: Mapped[str] = mapped_column(String(1024), nullable=False)
    file_name: Mapped[str] = mapped_column(String(512), nullable=False)
    mime_type: Mapped[str] = mapped_column(String(128), nullable=False, default="application/pdf")
    byte_size: Mapped[int] = mapped_column(BigInteger, nullable=False)
    content_hash: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    generation_number: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    is_latest: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    include_unreviewed: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    metadata_json: Mapped[dict[str, Any]] = mapped_column(JSONType, nullable=False, default=dict)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=utc_now,
        nullable=False,
        index=True,
    )

    document_version: Mapped["DocumentVersion | None"] = relationship(
        back_populates="generated_artifacts"
    )
    job: Mapped["ProcessingJob | None"] = relationship(back_populates="generated_artifacts")
    template: Mapped["PdfTemplate | None"] = relationship(back_populates="generated_artifacts")
    document_version_links: Mapped[list["ArtifactDocumentVersion"]] = relationship(
        back_populates="artifact",
        cascade="all, delete-orphan",
        order_by="ArtifactDocumentVersion.inclusion_order",
    )


class ArtifactDocumentVersion(UUIDPrimaryKeyMixin, Base):
    """Provenance join table linking generated artifacts to included document versions."""

    __tablename__ = "artifact_document_versions"
    __table_args__ = (
        UniqueConstraint(
            "artifact_id",
            "document_version_id",
            name="uq_artifact_doc_versions_artifact_version",
        ),
        UniqueConstraint(
            "artifact_id",
            "inclusion_order",
            name="uq_artifact_doc_versions_artifact_order",
        ),
    )

    artifact_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("generated_artifacts.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    document_version_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("document_versions.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    inclusion_order: Mapped[int] = mapped_column(Integer, nullable=False)
    was_approved_at_generation: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
    )
    review_record_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("review_records.id", ondelete="SET NULL"),
        nullable=True,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=utc_now,
        nullable=False,
    )

    artifact: Mapped["GeneratedArtifact"] = relationship(back_populates="document_version_links")
    document_version: Mapped["DocumentVersion"] = relationship(back_populates="artifact_links")
    review_record: Mapped["ReviewRecord | None"] = relationship(back_populates="artifact_links")


class PublishedArchive(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """ZIP archive packaging approved generated PDFs and a manifest.json."""

    __tablename__ = "published_archives"

    product_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("sap_products.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    release_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("sap_releases.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    publishing_job_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("processing_jobs.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    archive_job_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("processing_jobs.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    title: Mapped[str] = mapped_column(String(512), nullable=False)
    file_name: Mapped[str] = mapped_column(String(512), nullable=False)
    storage_key: Mapped[str] = mapped_column(String(1024), nullable=False, default="")
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="queued", index=True)
    included_artifact_ids: Mapped[list[str]] = mapped_column(
        JSONType,
        nullable=False,
        default=list,
        server_default="[]",
    )
    excluded_artifacts: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONType,
        nullable=False,
        default=list,
        server_default="[]",
    )
    included_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    failed_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    byte_size: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    content_hash: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)

    publishing_job: Mapped["ProcessingJob | None"] = relationship(foreign_keys=[publishing_job_id])
    archive_job: Mapped["ProcessingJob | None"] = relationship(foreign_keys=[archive_job_id])

