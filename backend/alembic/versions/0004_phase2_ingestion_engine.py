"""Phase 2 ingestion engine schema extensions.

Revision ID: 0004
Revises: 0003
Create Date: 2026-12-21 14:00:00.000000
"""

from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision: str = "0004"
down_revision: str | Sequence[str] | None = "0003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

JSONType = sa.JSON().with_variant(postgresql.JSONB(), "postgresql")


def upgrade() -> None:
    """Add Phase 2 source crawl metadata, document tracking fields, and discovered_urls."""
    # 1. Extend sources
    op.add_column(
        "sources",
        sa.Column("sap_product_category", sa.String(length=64), nullable=False, server_default="other"),
    )
    op.add_column(
        "sources",
        sa.Column("max_depth", sa.Integer(), nullable=False, server_default="2"),
    )
    op.add_column(
        "sources",
        sa.Column("max_pages", sa.Integer(), nullable=False, server_default="100"),
    )
    op.add_column(
        "sources",
        sa.Column("crawl_frequency_minutes", sa.Integer(), nullable=True),
    )
    op.add_column(
        "sources",
        sa.Column("allowed_domains", JSONType, nullable=False, server_default="[]"),
    )
    op.add_column(
        "sources",
        sa.Column("last_crawled_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "sources",
        sa.Column("health_status", sa.String(length=32), nullable=False, server_default="unknown"),
    )
    op.add_column(
        "sources",
        sa.Column("last_error", sa.Text(), nullable=True),
    )
    op.create_index("ix_sources_sap_product_category", "sources", ["sap_product_category"])

    # 2. Extend documents
    op.add_column(
        "documents",
        sa.Column("original_url", sa.String(length=2048), nullable=True),
    )
    op.add_column(
        "documents",
        sa.Column("sap_product_category", sa.String(length=64), nullable=True),
    )
    op.add_column(
        "documents",
        sa.Column("language", sa.String(length=32), nullable=True),
    )
    op.add_column(
        "documents",
        sa.Column("extraction_status", sa.String(length=32), nullable=False, server_default="pending"),
    )
    op.add_column(
        "documents",
        sa.Column("processing_status", sa.String(length=32), nullable=False, server_default="queued"),
    )
    op.add_column(
        "documents",
        sa.Column("last_error", sa.Text(), nullable=True),
    )
    op.create_index("ix_documents_sap_product_category", "documents", ["sap_product_category"])
    op.create_index("ix_documents_extraction_status", "documents", ["extraction_status"])
    op.create_index("ix_documents_processing_status", "documents", ["processing_status"])

    # 3. Extend document_versions
    op.add_column(
        "document_versions",
        sa.Column("content_fingerprint", sa.String(length=64), nullable=True),
    )
    op.add_column(
        "document_versions",
        sa.Column("published_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "document_versions",
        sa.Column("downloaded_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index(
        "ix_document_versions_content_fingerprint",
        "document_versions",
        ["content_fingerprint"],
    )

    # 4. Create discovered_urls table
    op.create_table(
        "discovered_urls",
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True, nullable=False),
        sa.Column("source_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("discovery_job_id", sa.Uuid(as_uuid=True), nullable=True),
        sa.Column("document_id", sa.Uuid(as_uuid=True), nullable=True),
        sa.Column("url", sa.String(length=2048), nullable=False),
        sa.Column("normalized_url", sa.String(length=2048), nullable=False),
        sa.Column("depth", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("discovered_from_url", sa.String(length=2048), nullable=True),
        sa.Column("discovery_method", sa.String(length=32), nullable=False, server_default="seed"),
        sa.Column("status", sa.String(length=32), nullable=False, server_default="pending"),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.ForeignKeyConstraint(["source_id"], ["sources.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["discovery_job_id"], ["processing_jobs.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["document_id"], ["documents.id"], ondelete="SET NULL"),
        sa.UniqueConstraint("source_id", "normalized_url", name="uq_discovered_urls_source_norm_url"),
    )
    op.create_index("ix_discovered_urls_source_id", "discovered_urls", ["source_id"])
    op.create_index("ix_discovered_urls_discovery_job_id", "discovered_urls", ["discovery_job_id"])
    op.create_index("ix_discovered_urls_document_id", "discovered_urls", ["document_id"])
    op.create_index("ix_discovered_urls_source_status", "discovered_urls", ["source_id", "status"])


def downgrade() -> None:
    """Revert Phase 2 schema extensions."""
    op.drop_index("ix_discovered_urls_source_status", table_name="discovered_urls")
    op.drop_index("ix_discovered_urls_document_id", table_name="discovered_urls")
    op.drop_index("ix_discovered_urls_discovery_job_id", table_name="discovered_urls")
    op.drop_index("ix_discovered_urls_source_id", table_name="discovered_urls")
    op.drop_table("discovered_urls")

    op.drop_index("ix_document_versions_content_fingerprint", table_name="document_versions")
    op.drop_column("document_versions", "downloaded_at")
    op.drop_column("document_versions", "published_at")
    op.drop_column("document_versions", "content_fingerprint")

    op.drop_index("ix_documents_processing_status", table_name="documents")
    op.drop_index("ix_documents_extraction_status", table_name="documents")
    op.drop_index("ix_documents_sap_product_category", table_name="documents")
    op.drop_column("documents", "last_error")
    op.drop_column("documents", "processing_status")
    op.drop_column("documents", "extraction_status")
    op.drop_column("documents", "language")
    op.drop_column("documents", "sap_product_category")
    op.drop_column("documents", "original_url")

    op.drop_index("ix_sources_sap_product_category", table_name="sources")
    op.drop_column("sources", "last_error")
    op.drop_column("sources", "health_status")
    op.drop_column("sources", "last_crawled_at")
    op.drop_column("sources", "allowed_domains")
    op.drop_column("sources", "crawl_frequency_minutes")
    op.drop_column("sources", "max_pages")
    op.drop_column("sources", "max_depth")
    op.drop_column("sources", "sap_product_category")

