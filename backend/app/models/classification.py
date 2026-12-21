"""Classification models: document_classifications and relational join tables."""

import uuid
from datetime import datetime
from typing import TYPE_CHECKING

from sqlalchemy import (
    JSON,
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Index,
    String,
    Text,
    UniqueConstraint,
    Uuid,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base, TimestampMixin, UUIDPrimaryKeyMixin, utc_now
from app.models.enums import ClassificationSource

JSONType = JSON().with_variant(JSONB(), "postgresql")

if TYPE_CHECKING:
    from app.models.ingestion import DocumentVersion
    from app.models.review import ReviewRecord
    from app.models.sap_taxonomy import (
        SapModule,
        SapProduct,
        SapTable,
        SapTopic,
        SapTransactionCode,
    )


class DocumentClassification(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Version-specific SAP classification for a document version."""

    __tablename__ = "document_classifications"
    __table_args__ = (
        Index(
            "uq_document_classifications_active_version",
            "document_version_id",
            unique=True,
            postgresql_where=text("is_active IS TRUE"),
            sqlite_where=text("is_active = 1"),
        ),
    )

    document_version_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("document_versions.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    sap_product_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("sap_products.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    sap_module_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("sap_modules.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    sap_topic_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("sap_topics.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    release_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("sap_releases.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    document_category: Mapped[str | None] = mapped_column(String(64), nullable=True)
    classification_method: Mapped[str] = mapped_column(
        String(64),
        nullable=False,
        default="rule_based_v1",
        server_default="rule_based_v1",
    )
    classification_source: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default=ClassificationSource.AUTO.value,
    )
    confidence_score: Mapped[float | None] = mapped_column(Float, nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    classified_by: Mapped[str | None] = mapped_column(String(255), nullable=True)
    evidence_json: Mapped[dict] = mapped_column(JSONType, nullable=False, default=dict, server_default="{}")
    analysis_json: Mapped[dict] = mapped_column(JSONType, nullable=False, default=dict, server_default="{}")

    document_version: Mapped["DocumentVersion"] = relationship(back_populates="classifications")
    sap_product: Mapped["SapProduct | None"] = relationship(back_populates="classifications")
    sap_module: Mapped["SapModule | None"] = relationship(back_populates="classifications")
    sap_topic: Mapped["SapTopic | None"] = relationship(back_populates="classifications")
    transaction_code_links: Mapped[list["ClassificationTransactionCode"]] = relationship(
        back_populates="classification",
        cascade="all, delete-orphan",
    )
    sap_table_links: Mapped[list["ClassificationSapTable"]] = relationship(
        back_populates="classification",
        cascade="all, delete-orphan",
    )
    review_records: Mapped[list["ReviewRecord"]] = relationship(back_populates="classification")


class ClassificationTransactionCode(UUIDPrimaryKeyMixin, Base):
    """Join table associating a document classification with SAP transaction codes."""

    __tablename__ = "classification_transaction_codes"
    __table_args__ = (
        UniqueConstraint(
            "classification_id",
            "transaction_code_id",
            name="uq_class_tcode_classification_tcode",
        ),
    )

    classification_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("document_classifications.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    transaction_code_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("sap_transaction_codes.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    confidence_score: Mapped[float | None] = mapped_column(Float, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=utc_now,
        nullable=False,
    )

    classification: Mapped["DocumentClassification"] = relationship(
        back_populates="transaction_code_links"
    )
    transaction_code: Mapped["SapTransactionCode"] = relationship(
        back_populates="classification_links"
    )


class ClassificationSapTable(UUIDPrimaryKeyMixin, Base):
    """Join table associating a document classification with SAP dictionary tables."""

    __tablename__ = "classification_sap_tables"
    __table_args__ = (
        UniqueConstraint(
            "classification_id",
            "sap_table_id",
            name="uq_class_sap_table_classification_table",
        ),
    )

    classification_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("document_classifications.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    sap_table_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("sap_tables.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    confidence_score: Mapped[float | None] = mapped_column(Float, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=utc_now,
        nullable=False,
    )

    classification: Mapped["DocumentClassification"] = relationship(
        back_populates="sap_table_links"
    )
    sap_table: Mapped["SapTable"] = relationship(back_populates="classification_links")

