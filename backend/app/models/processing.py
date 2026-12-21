"""Processing models: processing_jobs and processing_history."""

import uuid
from datetime import datetime
from typing import TYPE_CHECKING, Any

from sqlalchemy import JSON, DateTime, ForeignKey, Index, Integer, String, Text, Uuid, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base, TimestampMixin, UUIDPrimaryKeyMixin, utc_now
from app.models.enums import JobStage, JobStatus

if TYPE_CHECKING:
    from app.models.artifact import GeneratedArtifact
    from app.models.ingestion import Document, DocumentVersion

JSONType = JSON().with_variant(JSONB(), "postgresql")


class ProcessingJob(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Idempotent processing job tracking status, current stage, and outcome separately."""

    __tablename__ = "processing_jobs"
    __table_args__ = (
        Index(
            "uq_processing_jobs_idempotency_key",
            "idempotency_key",
            unique=True,
            postgresql_where=text("idempotency_key IS NOT NULL"),
            sqlite_where=text("idempotency_key IS NOT NULL"),
        ),
        Index("ix_processing_jobs_status_stage", "status", "current_stage"),
    )

    document_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("documents.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    document_version_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("document_versions.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    job_type: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    idempotency_key: Mapped[str | None] = mapped_column(String(255), nullable=True)
    celery_task_id: Mapped[str | None] = mapped_column(String(255), nullable=True, index=True)

    status: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default=JobStatus.QUEUED.value,
    )
    current_stage: Mapped[str] = mapped_column(
        String(64),
        nullable=False,
        default=JobStage.PENDING.value,
    )
    outcome: Mapped[str | None] = mapped_column(String(64), nullable=True)

    attempt_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    max_attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=3)
    error_code: Mapped[str | None] = mapped_column(String(128), nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    payload_json: Mapped[dict[str, Any]] = mapped_column(JSONType, nullable=False, default=dict)

    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    document: Mapped["Document | None"] = relationship(back_populates="processing_jobs")
    document_version: Mapped["DocumentVersion | None"] = relationship(
        back_populates="processing_jobs"
    )
    history_entries: Mapped[list["ProcessingHistory"]] = relationship(
        back_populates="job",
        cascade="all, delete-orphan",
        order_by="ProcessingHistory.created_at",
    )
    generated_artifacts: Mapped[list["GeneratedArtifact"]] = relationship(back_populates="job")


class ProcessingHistory(UUIDPrimaryKeyMixin, Base):
    """Append-only audit trail of stage transitions and outcomes for a processing job."""

    __tablename__ = "processing_history"

    job_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("processing_jobs.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    document_version_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("document_versions.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    stage: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    outcome: Mapped[str | None] = mapped_column(String(64), nullable=True)
    message: Mapped[str] = mapped_column(Text, nullable=False)
    details_json: Mapped[dict[str, Any]] = mapped_column(JSONType, nullable=False, default=dict)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=utc_now,
        nullable=False,
        index=True,
    )

    job: Mapped["ProcessingJob"] = relationship(back_populates="history_entries")
    document_version: Mapped["DocumentVersion | None"] = relationship(
        back_populates="processing_history_entries"
    )

