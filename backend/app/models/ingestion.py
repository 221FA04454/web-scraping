"""Ingestion models: sources, documents, and document_versions."""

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
    ForeignKeyConstraint,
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

from app.db.base import Base, TimestampMixin, UUIDPrimaryKeyMixin
from app.models.enums import (
    AcquisitionMethod,
    DiscoveredUrlStatus,
    DocumentStatus,
    ExtractionStatus,
    JobStatus,
    SapProductCategory,
    SourceAccessStatus,
    SourceType,
)

if TYPE_CHECKING:
    from app.models.artifact import ArtifactDocumentVersion, GeneratedArtifact
    from app.models.classification import DocumentClassification
    from app.models.extraction import ExtractedContent
    from app.models.processing import ProcessingHistory, ProcessingJob
    from app.models.review import ReviewRecord
    from app.models.sap_taxonomy import SapProduct, SapRelease, SapTopic

JSONType = JSON().with_variant(JSONB(), "postgresql")


class Source(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Authorized documentation source (URL seed, file upload batch, etc.)."""

    __tablename__ = "sources"

    name: Mapped[str] = mapped_column(String(255), nullable=False)
    source_type: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default=SourceType.URL.value,
    )
    sap_product_category: Mapped[str] = mapped_column(
        String(64),
        nullable=False,
        default=SapProductCategory.OTHER.value,
        server_default=SapProductCategory.OTHER.value,
        index=True,
    )
    product_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("sap_products.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    acquisition_method: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default=AcquisitionMethod.WEB_CRAWL.value,
        server_default=AcquisitionMethod.WEB_CRAWL.value,
    )
    access_status: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default=SourceAccessStatus.UNKNOWN.value,
        server_default=SourceAccessStatus.UNKNOWN.value,
    )
    last_validated_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    last_collected_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    base_url: Mapped[str | None] = mapped_column(String(2048), nullable=True)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    respect_robots_txt: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    max_depth: Mapped[int] = mapped_column(Integer, nullable=False, default=2, server_default="2")
    max_pages: Mapped[int] = mapped_column(Integer, nullable=False, default=100, server_default="100")
    crawl_frequency_minutes: Mapped[int | None] = mapped_column(Integer, nullable=True)
    allowed_domains: Mapped[list[str]] = mapped_column(
        JSONType,
        nullable=False,
        default=list,
        server_default="[]",
    )
    last_crawled_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    health_status: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default="unknown",
        server_default="unknown",
    )
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    crawl_config: Mapped[dict[str, Any]] = mapped_column(
        JSONType,
        nullable=False,
        default=dict,
    )

    documents: Mapped[list["Document"]] = relationship(
        back_populates="source",
        cascade="all, delete-orphan",
    )
    discovered_urls: Mapped[list["DiscoveredUrl"]] = relationship(
        back_populates="source",
        cascade="all, delete-orphan",
    )
    product: Mapped["SapProduct | None"] = relationship()
    release_links: Mapped[list["SourceRelease"]] = relationship(
        back_populates="source",
        cascade="all, delete-orphan",
    )
    topic_links: Mapped[list["SourceTopic"]] = relationship(
        back_populates="source",
        cascade="all, delete-orphan",
    )


class Document(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Logical document entity whose current_version_id points to its active version."""

    __tablename__ = "documents"
    __table_args__ = (
        ForeignKeyConstraint(
            ["id", "current_version_id"],
            ["document_versions.document_id", "document_versions.id"],
            name="fk_documents_current_version_composite",
            deferrable=True,
            initially="DEFERRED",
            use_alter=True,
        ),
        Index(
            "uq_documents_source_canonical_url",
            "source_id",
            "canonical_url",
            unique=True,
            postgresql_where=text("canonical_url IS NOT NULL"),
            sqlite_where=text("canonical_url IS NOT NULL"),
        ),
    )

    source_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("sources.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    canonical_url: Mapped[str | None] = mapped_column(String(2048), nullable=True)
    original_url: Mapped[str | None] = mapped_column(String(2048), nullable=True)
    title: Mapped[str] = mapped_column(String(512), nullable=False)
    document_type: Mapped[str] = mapped_column(String(64), nullable=False)
    sap_product_category: Mapped[str | None] = mapped_column(
        String(64),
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
    acquisition_method: Mapped[str | None] = mapped_column(String(32), nullable=True)
    language: Mapped[str | None] = mapped_column(String(32), nullable=True)
    current_version_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        nullable=True,
    )
    status: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default=DocumentStatus.ACTIVE.value,
        index=True,
    )
    extraction_status: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default=ExtractionStatus.PENDING.value,
        server_default=ExtractionStatus.PENDING.value,
        index=True,
    )
    processing_status: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default=JobStatus.QUEUED.value,
        server_default=JobStatus.QUEUED.value,
        index=True,
    )
    analysis_status: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default="pending",
        server_default="pending",
        index=True,
    )
    supersedes_document_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("documents.id", ondelete="SET NULL"),
        nullable=True,
    )
    version_conflict_status: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default="none",
        server_default="none",
    )
    version_conflict_details: Mapped[str | None] = mapped_column(Text, nullable=True)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)

    source: Mapped["Source"] = relationship(back_populates="documents")
    versions: Mapped[list["DocumentVersion"]] = relationship(
        back_populates="document",
        foreign_keys="DocumentVersion.document_id",
        cascade="all, delete-orphan",
        order_by="DocumentVersion.version_number",
    )
    current_version: Mapped["DocumentVersion | None"] = relationship(
        foreign_keys=[current_version_id],
        primaryjoin="and_(Document.id == DocumentVersion.document_id, "
        "Document.current_version_id == DocumentVersion.id)",
        post_update=True,
        viewonly=True,
    )
    processing_jobs: Mapped[list["ProcessingJob"]] = relationship(
        back_populates="document",
    )
    topic_links: Mapped[list["DocumentTopic"]] = relationship(
        back_populates="document",
        cascade="all, delete-orphan",
    )


class DocumentVersion(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Immutable preserved version of a document with content-hash deduplication."""

    __tablename__ = "document_versions"
    __table_args__ = (
        UniqueConstraint("document_id", "id", name="uq_document_versions_document_id_id"),
        UniqueConstraint(
            "document_id",
            "version_number",
            name="uq_document_versions_document_id_version_number",
        ),
        UniqueConstraint(
            "document_id",
            "content_hash",
            name="uq_document_versions_document_id_content_hash",
        ),
        Index("ix_document_versions_content_hash", "content_hash"),
    )

    document_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("documents.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    version_number: Mapped[int] = mapped_column(Integer, nullable=False)
    content_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    content_fingerprint: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    raw_storage_key: Mapped[str] = mapped_column(String(1024), nullable=False)
    mime_type: Mapped[str] = mapped_column(String(128), nullable=False)
    byte_size: Mapped[int] = mapped_column(BigInteger, nullable=False)
    source_url: Mapped[str | None] = mapped_column(String(2048), nullable=True)
    etag: Mapped[str | None] = mapped_column(String(255), nullable=True)
    last_modified: Mapped[str | None] = mapped_column(String(255), nullable=True)
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    downloaded_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    metadata_json: Mapped[dict[str, Any]] = mapped_column(
        JSONType,
        nullable=False,
        default=dict,
    )

    document: Mapped["Document"] = relationship(
        back_populates="versions",
        foreign_keys=[document_id],
    )
    processing_jobs: Mapped[list["ProcessingJob"]] = relationship(
        back_populates="document_version",
    )
    processing_history_entries: Mapped[list["ProcessingHistory"]] = relationship(
        back_populates="document_version",
    )
    extracted_content: Mapped["ExtractedContent | None"] = relationship(
        back_populates="document_version",
        uselist=False,
        cascade="all, delete-orphan",
    )
    classifications: Mapped[list["DocumentClassification"]] = relationship(
        back_populates="document_version",
        cascade="all, delete-orphan",
    )
    review_records: Mapped[list["ReviewRecord"]] = relationship(
        back_populates="document_version",
        cascade="all, delete-orphan",
    )
    generated_artifacts: Mapped[list["GeneratedArtifact"]] = relationship(
        back_populates="document_version",
    )
    artifact_links: Mapped[list["ArtifactDocumentVersion"]] = relationship(
        back_populates="document_version",
    )


class DiscoveredUrl(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """URL discovered during source crawling or sitemap parsing."""

    __tablename__ = "discovered_urls"
    __table_args__ = (
        UniqueConstraint("source_id", "normalized_url", name="uq_discovered_urls_source_norm_url"),
        Index("ix_discovered_urls_source_status", "source_id", "status"),
    )

    source_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("sources.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    discovery_job_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("processing_jobs.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    document_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("documents.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    url: Mapped[str] = mapped_column(String(2048), nullable=False)
    normalized_url: Mapped[str] = mapped_column(String(2048), nullable=False)
    depth: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    discovered_from_url: Mapped[str | None] = mapped_column(String(2048), nullable=True)
    discovery_method: Mapped[str] = mapped_column(String(32), nullable=False, default="seed")
    status: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default=DiscoveredUrlStatus.PENDING.value,
    )
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)

    source: Mapped["Source"] = relationship(back_populates="discovered_urls")


class SourceRelease(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Associates a documentation source with applicable SAP releases."""

    __tablename__ = "source_releases"
    __table_args__ = (
        UniqueConstraint("source_id", "release_id", name="uq_source_releases_source_release"),
    )

    source_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("sources.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    release_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("sap_releases.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )

    source: Mapped["Source"] = relationship(back_populates="release_links")
    release: Mapped["SapRelease"] = relationship(back_populates="source_links")


class SourceTopic(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Associates a documentation source with applicable SAP topics."""

    __tablename__ = "source_topics"
    __table_args__ = (
        UniqueConstraint("source_id", "topic_id", name="uq_source_topics_source_topic"),
    )

    source_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("sources.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    topic_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("sap_topics.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )

    source: Mapped["Source"] = relationship(back_populates="topic_links")
    topic: Mapped["SapTopic"] = relationship(back_populates="source_links")


class DocumentTopic(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Associates a collected document with SAP topics/subtopics and tracks provenance."""

    __tablename__ = "document_topics"
    __table_args__ = (
        UniqueConstraint(
            "document_id",
            "topic_id",
            "mapping_source",
            name="uq_document_topics_doc_topic_source",
        ),
    )

    document_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("documents.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    topic_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("sap_topics.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    mapping_source: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default="user_selected",
        server_default="user_selected",
    )
    confidence_score: Mapped[float | None] = mapped_column(Float, nullable=True)
    evidence_json: Mapped[dict[str, Any]] = mapped_column(
        JSONType,
        nullable=False,
        default=dict,
        server_default="{}",
    )
    review_status: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default="pending",
        server_default="pending",
    )
    is_verified: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
        server_default="0",
    )

    document: Mapped["Document"] = relationship(back_populates="topic_links")
    topic: Mapped["SapTopic"] = relationship()

