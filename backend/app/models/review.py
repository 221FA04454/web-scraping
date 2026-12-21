"""Human review and approval workflow model: review_records."""

import uuid
from datetime import datetime
from typing import TYPE_CHECKING

from sqlalchemy import Boolean, DateTime, ForeignKey, Index, String, Text, Uuid, text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base, UUIDPrimaryKeyMixin, utc_now
from app.models.enums import ReviewStatus

if TYPE_CHECKING:
    from app.models.artifact import ArtifactDocumentVersion
    from app.models.classification import DocumentClassification
    from app.models.ingestion import DocumentVersion


class ReviewRecord(UUIDPrimaryKeyMixin, Base):
    """Human review decision for a specific document version."""

    __tablename__ = "review_records"
    __table_args__ = (
        Index(
            "uq_review_records_current_version",
            "document_version_id",
            unique=True,
            postgresql_where=text("is_current IS TRUE"),
            sqlite_where=text("is_current = 1"),
        ),
    )

    document_version_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("document_versions.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    classification_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("document_classifications.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    review_status: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default=ReviewStatus.PENDING.value,
        index=True,
    )
    reviewer_name: Mapped[str] = mapped_column(String(255), nullable=False)
    comments: Mapped[str | None] = mapped_column(Text, nullable=True)
    is_current: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    reviewed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=utc_now,
        nullable=False,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=utc_now,
        nullable=False,
    )

    document_version: Mapped["DocumentVersion"] = relationship(back_populates="review_records")
    classification: Mapped["DocumentClassification | None"] = relationship(
        back_populates="review_records"
    )
    artifact_links: Mapped[list["ArtifactDocumentVersion"]] = relationship(
        back_populates="review_record"
    )

