"""SAP taxonomy models: products, modules, topics, transaction codes, and SAP tables."""

import uuid
from typing import TYPE_CHECKING

from sqlalchemy import Boolean, ForeignKey, Integer, String, Text, UniqueConstraint, Uuid
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base, TimestampMixin, UUIDPrimaryKeyMixin

if TYPE_CHECKING:
    from app.models.classification import (
        ClassificationSapTable,
        ClassificationTransactionCode,
        DocumentClassification,
    )
    from app.models.ingestion import SourceRelease, SourceTopic


class SapProduct(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """SAP product taxonomy entry (e.g., S/4HANA, ECC, BTP)."""

    __tablename__ = "sap_products"

    code: Mapped[str] = mapped_column(String(64), nullable=False, unique=True, index=True)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)

    modules: Mapped[list["SapModule"]] = relationship(back_populates="product")
    releases: Mapped[list["SapRelease"]] = relationship(
        back_populates="product",
        cascade="all, delete-orphan",
    )
    topics: Mapped[list["SapTopic"]] = relationship(back_populates="product")
    classifications: Mapped[list["DocumentClassification"]] = relationship(
        back_populates="sap_product"
    )


class SapRelease(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Product-specific SAP release (e.g., SAP S/4HANA 2023)."""

    __tablename__ = "sap_releases"
    __table_args__ = (
        UniqueConstraint("product_id", "code", name="uq_sap_releases_product_code"),
    )

    product_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("sap_products.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    code: Mapped[str] = mapped_column(String(64), nullable=False)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    release_year: Mapped[int | None] = mapped_column(Integer, nullable=True)
    is_default: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default="0")
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True, server_default="1")

    product: Mapped["SapProduct"] = relationship(back_populates="releases")
    topics: Mapped[list["SapTopic"]] = relationship(back_populates="release")
    source_links: Mapped[list["SourceRelease"]] = relationship(
        back_populates="release",
        cascade="all, delete-orphan",
    )


class SapModule(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """SAP functional or technical module (e.g., FI, MM, SD, BASIS)."""

    __tablename__ = "sap_modules"

    product_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("sap_products.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    code: Mapped[str] = mapped_column(String(64), nullable=False, unique=True, index=True)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)

    product: Mapped["SapProduct | None"] = relationship(back_populates="modules")
    transaction_codes: Mapped[list["SapTransactionCode"]] = relationship(back_populates="module")
    sap_tables: Mapped[list["SapTable"]] = relationship(back_populates="module")
    classifications: Mapped[list["DocumentClassification"]] = relationship(
        back_populates="sap_module"
    )


class SapTopic(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Hierarchical SAP documentation topic."""

    __tablename__ = "sap_topics"

    parent_topic_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("sap_topics.id", ondelete="SET NULL"),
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
    code: Mapped[str] = mapped_column(String(128), nullable=False, unique=True, index=True)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    topic_type: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default="topic",
        server_default="topic",
    )
    sort_order: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)

    product: Mapped["SapProduct | None"] = relationship(back_populates="topics")
    release: Mapped["SapRelease | None"] = relationship(back_populates="topics")
    parent_topic: Mapped["SapTopic | None"] = relationship(
        remote_side="SapTopic.id",
        back_populates="child_topics",
    )
    child_topics: Mapped[list["SapTopic"]] = relationship(back_populates="parent_topic")
    source_links: Mapped[list["SourceTopic"]] = relationship(
        back_populates="topic",
        cascade="all, delete-orphan",
    )
    classifications: Mapped[list["DocumentClassification"]] = relationship(
        back_populates="sap_topic"
    )


class SapTransactionCode(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """SAP transaction code (T-Code) catalog entry (e.g., SE38, FB50, VA01)."""

    __tablename__ = "sap_transaction_codes"

    tcode: Mapped[str] = mapped_column(String(64), nullable=False, unique=True, index=True)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    module_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("sap_modules.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)

    module: Mapped["SapModule | None"] = relationship(back_populates="transaction_codes")
    classification_links: Mapped[list["ClassificationTransactionCode"]] = relationship(
        back_populates="transaction_code",
        cascade="all, delete-orphan",
    )


class SapTable(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """SAP dictionary table catalog entry (e.g., BKPF, MARA, VBAK)."""

    __tablename__ = "sap_tables"

    table_name: Mapped[str] = mapped_column(String(64), nullable=False, unique=True, index=True)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    module_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("sap_modules.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    table_category: Mapped[str | None] = mapped_column(String(64), nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)

    module: Mapped["SapModule | None"] = relationship(back_populates="sap_tables")
    classification_links: Mapped[list["ClassificationSapTable"]] = relationship(
        back_populates="sap_table",
        cascade="all, delete-orphan",
    )

