"""New relational schema for Universal SAP Documentation Scraper v2 (19 core tables).

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-21 00:01:00.000000
"""

from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision: str = "0002"
down_revision: str | Sequence[str] | None = "0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

JSONType = sa.JSON().with_variant(postgresql.JSONB(), "postgresql")


def upgrade() -> None:
    """Create all 19 core relational tables, composite deferred FKs, and partial unique indexes."""
    # 1. sources
    op.create_table(
        "sources",
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True, nullable=False),
        sa.Column("name", sa.String(length=255), nullable=False),
        sa.Column("source_type", sa.String(length=32), nullable=False, server_default="url"),
        sa.Column("base_url", sa.String(length=2048), nullable=True),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column(
            "respect_robots_txt",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("true"),
        ),
        sa.Column("crawl_config", JSONType, nullable=False, server_default=sa.text("'{}'")),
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
    )

    # 2. documents (composite deferred FK to document_versions added after document_versions)
    op.create_table(
        "documents",
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True, nullable=False),
        sa.Column(
            "source_id",
            sa.Uuid(as_uuid=True),
            sa.ForeignKey("sources.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column("canonical_url", sa.String(length=2048), nullable=True),
        sa.Column("title", sa.String(length=512), nullable=False),
        sa.Column("document_type", sa.String(length=64), nullable=False),
        sa.Column("current_version_id", sa.Uuid(as_uuid=True), nullable=True),
        sa.Column("status", sa.String(length=32), nullable=False, server_default="active"),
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
    )
    op.create_index("ix_documents_source_id", "documents", ["source_id"])
    op.create_index("ix_documents_status", "documents", ["status"])
    op.create_index(
        "uq_documents_source_canonical_url",
        "documents",
        ["source_id", "canonical_url"],
        unique=True,
        postgresql_where=sa.text("canonical_url IS NOT NULL"),
    )

    # 3. document_versions
    op.create_table(
        "document_versions",
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True, nullable=False),
        sa.Column(
            "document_id",
            sa.Uuid(as_uuid=True),
            sa.ForeignKey("documents.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("version_number", sa.Integer(), nullable=False),
        sa.Column("content_hash", sa.String(length=64), nullable=False),
        sa.Column("raw_storage_key", sa.String(length=1024), nullable=False),
        sa.Column("mime_type", sa.String(length=128), nullable=False),
        sa.Column("byte_size", sa.BigInteger(), nullable=False),
        sa.Column("source_url", sa.String(length=2048), nullable=True),
        sa.Column("etag", sa.String(length=255), nullable=True),
        sa.Column("last_modified", sa.String(length=255), nullable=True),
        sa.Column("metadata_json", JSONType, nullable=False, server_default=sa.text("'{}'")),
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
        sa.UniqueConstraint("document_id", "id", name="uq_document_versions_document_id_id"),
        sa.UniqueConstraint(
            "document_id",
            "version_number",
            name="uq_document_versions_document_id_version_number",
        ),
        sa.UniqueConstraint(
            "document_id",
            "content_hash",
            name="uq_document_versions_document_id_content_hash",
        ),
    )
    op.create_index("ix_document_versions_document_id", "document_versions", ["document_id"])
    op.create_index("ix_document_versions_content_hash", "document_versions", ["content_hash"])

    # Deferred composite foreign key: documents(id, current_version_id) -> document_versions(document_id, id)
    op.create_foreign_key(
        "fk_documents_current_version_composite",
        "documents",
        "document_versions",
        ["id", "current_version_id"],
        ["document_id", "id"],
        deferrable=True,
        initially="DEFERRED",
    )

    # 4. processing_jobs
    op.create_table(
        "processing_jobs",
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True, nullable=False),
        sa.Column(
            "document_id",
            sa.Uuid(as_uuid=True),
            sa.ForeignKey("documents.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column(
            "document_version_id",
            sa.Uuid(as_uuid=True),
            sa.ForeignKey("document_versions.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("job_type", sa.String(length=64), nullable=False),
        sa.Column("idempotency_key", sa.String(length=255), nullable=True),
        sa.Column("celery_task_id", sa.String(length=255), nullable=True),
        sa.Column("status", sa.String(length=32), nullable=False, server_default="queued"),
        sa.Column("current_stage", sa.String(length=64), nullable=False, server_default="pending"),
        sa.Column("outcome", sa.String(length=64), nullable=True),
        sa.Column("attempt_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("max_attempts", sa.Integer(), nullable=False, server_default="3"),
        sa.Column("error_code", sa.String(length=128), nullable=True),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column("payload_json", JSONType, nullable=False, server_default=sa.text("'{}'")),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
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
    )
    op.create_index("ix_processing_jobs_document_id", "processing_jobs", ["document_id"])
    op.create_index(
        "ix_processing_jobs_document_version_id",
        "processing_jobs",
        ["document_version_id"],
    )
    op.create_index("ix_processing_jobs_job_type", "processing_jobs", ["job_type"])
    op.create_index("ix_processing_jobs_celery_task_id", "processing_jobs", ["celery_task_id"])
    op.create_index(
        "ix_processing_jobs_status_stage",
        "processing_jobs",
        ["status", "current_stage"],
    )
    op.create_index(
        "uq_processing_jobs_idempotency_key",
        "processing_jobs",
        ["idempotency_key"],
        unique=True,
        postgresql_where=sa.text("idempotency_key IS NOT NULL"),
    )

    # 5. processing_history
    op.create_table(
        "processing_history",
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True, nullable=False),
        sa.Column(
            "job_id",
            sa.Uuid(as_uuid=True),
            sa.ForeignKey("processing_jobs.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "document_version_id",
            sa.Uuid(as_uuid=True),
            sa.ForeignKey("document_versions.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("stage", sa.String(length=64), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("outcome", sa.String(length=64), nullable=True),
        sa.Column("message", sa.Text(), nullable=False),
        sa.Column("details_json", JSONType, nullable=False, server_default=sa.text("'{}'")),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
    )
    op.create_index("ix_processing_history_job_id", "processing_history", ["job_id"])
    op.create_index(
        "ix_processing_history_document_version_id",
        "processing_history",
        ["document_version_id"],
    )
    op.create_index("ix_processing_history_created_at", "processing_history", ["created_at"])

    # 6. extracted_contents
    op.create_table(
        "extracted_contents",
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True, nullable=False),
        sa.Column(
            "document_version_id",
            sa.Uuid(as_uuid=True),
            sa.ForeignKey("document_versions.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("extractor_name", sa.String(length=128), nullable=False),
        sa.Column("extractor_version", sa.String(length=64), nullable=False),
        sa.Column("language", sa.String(length=32), nullable=True),
        sa.Column("title", sa.String(length=512), nullable=True),
        sa.Column("summary", sa.Text(), nullable=True),
        sa.Column("full_text", sa.Text(), nullable=False, server_default=""),
        sa.Column("word_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("char_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("metadata_json", JSONType, nullable=False, server_default=sa.text("'{}'")),
        sa.Column(
            "extracted_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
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
        sa.UniqueConstraint(
            "document_version_id",
            name="uq_extracted_contents_document_version_id",
        ),
    )
    op.create_index(
        "ix_extracted_contents_document_version_id",
        "extracted_contents",
        ["document_version_id"],
    )

    # 7. extracted_sections
    op.create_table(
        "extracted_sections",
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True, nullable=False),
        sa.Column(
            "extracted_content_id",
            sa.Uuid(as_uuid=True),
            sa.ForeignKey("extracted_contents.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "parent_section_id",
            sa.Uuid(as_uuid=True),
            sa.ForeignKey("extracted_sections.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("section_order", sa.Integer(), nullable=False),
        sa.Column("heading_level", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("heading", sa.String(length=512), nullable=False),
        sa.Column("anchor", sa.String(length=255), nullable=True),
        sa.Column("content_text", sa.Text(), nullable=False, server_default=""),
        sa.Column("page_number", sa.Integer(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.UniqueConstraint(
            "extracted_content_id",
            "section_order",
            name="uq_extracted_sections_content_order",
        ),
    )
    op.create_index(
        "ix_extracted_sections_extracted_content_id",
        "extracted_sections",
        ["extracted_content_id"],
    )

    # 8. extracted_images
    op.create_table(
        "extracted_images",
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True, nullable=False),
        sa.Column(
            "extracted_content_id",
            sa.Uuid(as_uuid=True),
            sa.ForeignKey("extracted_contents.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("image_order", sa.Integer(), nullable=False),
        sa.Column("storage_key", sa.String(length=1024), nullable=False),
        sa.Column("original_url", sa.String(length=2048), nullable=True),
        sa.Column("alt_text", sa.String(length=512), nullable=True),
        sa.Column("caption", sa.Text(), nullable=True),
        sa.Column("mime_type", sa.String(length=128), nullable=False),
        sa.Column("width", sa.Integer(), nullable=True),
        sa.Column("height", sa.Integer(), nullable=True),
        sa.Column("byte_size", sa.BigInteger(), nullable=False),
        sa.Column("content_hash", sa.String(length=64), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.UniqueConstraint(
            "extracted_content_id",
            "image_order",
            name="uq_extracted_images_content_order",
        ),
    )
    op.create_index(
        "ix_extracted_images_extracted_content_id",
        "extracted_images",
        ["extracted_content_id"],
    )
    op.create_index("ix_extracted_images_content_hash", "extracted_images", ["content_hash"])

    # 9. sap_products
    op.create_table(
        "sap_products",
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True, nullable=False),
        sa.Column("code", sa.String(length=64), nullable=False, unique=True),
        sa.Column("name", sa.String(length=255), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.text("true")),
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
    )
    op.create_index("ix_sap_products_code", "sap_products", ["code"], unique=True)

    # 10. sap_modules
    op.create_table(
        "sap_modules",
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True, nullable=False),
        sa.Column(
            "product_id",
            sa.Uuid(as_uuid=True),
            sa.ForeignKey("sap_products.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("code", sa.String(length=64), nullable=False, unique=True),
        sa.Column("name", sa.String(length=255), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.text("true")),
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
    )
    op.create_index("ix_sap_modules_product_id", "sap_modules", ["product_id"])
    op.create_index("ix_sap_modules_code", "sap_modules", ["code"], unique=True)

    # 11. sap_topics
    op.create_table(
        "sap_topics",
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True, nullable=False),
        sa.Column(
            "parent_topic_id",
            sa.Uuid(as_uuid=True),
            sa.ForeignKey("sap_topics.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("code", sa.String(length=128), nullable=False, unique=True),
        sa.Column("name", sa.String(length=255), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.text("true")),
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
    )
    op.create_index("ix_sap_topics_parent_topic_id", "sap_topics", ["parent_topic_id"])
    op.create_index("ix_sap_topics_code", "sap_topics", ["code"], unique=True)

    # 12. sap_transaction_codes
    op.create_table(
        "sap_transaction_codes",
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True, nullable=False),
        sa.Column("tcode", sa.String(length=64), nullable=False, unique=True),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column(
            "module_id",
            sa.Uuid(as_uuid=True),
            sa.ForeignKey("sap_modules.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.text("true")),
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
    )
    op.create_index("ix_sap_transaction_codes_tcode", "sap_transaction_codes", ["tcode"], unique=True)
    op.create_index("ix_sap_transaction_codes_module_id", "sap_transaction_codes", ["module_id"])

    # 13. sap_tables
    op.create_table(
        "sap_tables",
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True, nullable=False),
        sa.Column("table_name", sa.String(length=64), nullable=False, unique=True),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column(
            "module_id",
            sa.Uuid(as_uuid=True),
            sa.ForeignKey("sap_modules.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("table_category", sa.String(length=64), nullable=True),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.text("true")),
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
    )
    op.create_index("ix_sap_tables_table_name", "sap_tables", ["table_name"], unique=True)
    op.create_index("ix_sap_tables_module_id", "sap_tables", ["module_id"])

    # 14. document_classifications
    op.create_table(
        "document_classifications",
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True, nullable=False),
        sa.Column(
            "document_version_id",
            sa.Uuid(as_uuid=True),
            sa.ForeignKey("document_versions.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "sap_product_id",
            sa.Uuid(as_uuid=True),
            sa.ForeignKey("sap_products.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column(
            "sap_module_id",
            sa.Uuid(as_uuid=True),
            sa.ForeignKey("sap_modules.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column(
            "sap_topic_id",
            sa.Uuid(as_uuid=True),
            sa.ForeignKey("sap_topics.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("classification_source", sa.String(length=32), nullable=False, server_default="auto"),
        sa.Column("confidence_score", sa.Float(), nullable=True),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column("classified_by", sa.String(length=255), nullable=True),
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
    )
    op.create_index(
        "ix_document_classifications_document_version_id",
        "document_classifications",
        ["document_version_id"],
    )
    op.create_index(
        "ix_document_classifications_sap_product_id",
        "document_classifications",
        ["sap_product_id"],
    )
    op.create_index(
        "ix_document_classifications_sap_module_id",
        "document_classifications",
        ["sap_module_id"],
    )
    op.create_index(
        "ix_document_classifications_sap_topic_id",
        "document_classifications",
        ["sap_topic_id"],
    )
    op.create_index(
        "uq_document_classifications_active_version",
        "document_classifications",
        ["document_version_id"],
        unique=True,
        postgresql_where=sa.text("is_active IS TRUE"),
    )

    # 15. classification_transaction_codes
    op.create_table(
        "classification_transaction_codes",
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True, nullable=False),
        sa.Column(
            "classification_id",
            sa.Uuid(as_uuid=True),
            sa.ForeignKey("document_classifications.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "transaction_code_id",
            sa.Uuid(as_uuid=True),
            sa.ForeignKey("sap_transaction_codes.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("confidence_score", sa.Float(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.UniqueConstraint(
            "classification_id",
            "transaction_code_id",
            name="uq_class_tcode_classification_tcode",
        ),
    )
    op.create_index(
        "ix_classification_transaction_codes_classification_id",
        "classification_transaction_codes",
        ["classification_id"],
    )
    op.create_index(
        "ix_classification_transaction_codes_transaction_code_id",
        "classification_transaction_codes",
        ["transaction_code_id"],
    )

    # 16. classification_sap_tables
    op.create_table(
        "classification_sap_tables",
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True, nullable=False),
        sa.Column(
            "classification_id",
            sa.Uuid(as_uuid=True),
            sa.ForeignKey("document_classifications.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "sap_table_id",
            sa.Uuid(as_uuid=True),
            sa.ForeignKey("sap_tables.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("confidence_score", sa.Float(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.UniqueConstraint(
            "classification_id",
            "sap_table_id",
            name="uq_class_sap_table_classification_table",
        ),
    )
    op.create_index(
        "ix_classification_sap_tables_classification_id",
        "classification_sap_tables",
        ["classification_id"],
    )
    op.create_index(
        "ix_classification_sap_tables_sap_table_id",
        "classification_sap_tables",
        ["sap_table_id"],
    )

    # 17. review_records
    op.create_table(
        "review_records",
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True, nullable=False),
        sa.Column(
            "document_version_id",
            sa.Uuid(as_uuid=True),
            sa.ForeignKey("document_versions.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "classification_id",
            sa.Uuid(as_uuid=True),
            sa.ForeignKey("document_classifications.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("review_status", sa.String(length=32), nullable=False, server_default="pending"),
        sa.Column("reviewer_name", sa.String(length=255), nullable=False),
        sa.Column("comments", sa.Text(), nullable=True),
        sa.Column("is_current", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column(
            "reviewed_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
    )
    op.create_index(
        "ix_review_records_document_version_id",
        "review_records",
        ["document_version_id"],
    )
    op.create_index(
        "ix_review_records_classification_id",
        "review_records",
        ["classification_id"],
    )
    op.create_index("ix_review_records_review_status", "review_records", ["review_status"])
    op.create_index(
        "uq_review_records_current_version",
        "review_records",
        ["document_version_id"],
        unique=True,
        postgresql_where=sa.text("is_current IS TRUE"),
    )

    # 18. generated_artifacts
    op.create_table(
        "generated_artifacts",
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True, nullable=False),
        sa.Column("artifact_type", sa.String(length=32), nullable=False, server_default="single_pdf"),
        sa.Column(
            "document_version_id",
            sa.Uuid(as_uuid=True),
            sa.ForeignKey("document_versions.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column(
            "job_id",
            sa.Uuid(as_uuid=True),
            sa.ForeignKey("processing_jobs.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("title", sa.String(length=512), nullable=False),
        sa.Column("storage_key", sa.String(length=1024), nullable=False),
        sa.Column("file_name", sa.String(length=512), nullable=False),
        sa.Column("mime_type", sa.String(length=128), nullable=False, server_default="application/pdf"),
        sa.Column("byte_size", sa.BigInteger(), nullable=False),
        sa.Column("content_hash", sa.String(length=64), nullable=False),
        sa.Column("generation_number", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("is_latest", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("include_unreviewed", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("metadata_json", JSONType, nullable=False, server_default=sa.text("'{}'")),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
    )
    op.create_index("ix_generated_artifacts_artifact_type", "generated_artifacts", ["artifact_type"])
    op.create_index(
        "ix_generated_artifacts_document_version_id",
        "generated_artifacts",
        ["document_version_id"],
    )
    op.create_index("ix_generated_artifacts_job_id", "generated_artifacts", ["job_id"])
    op.create_index("ix_generated_artifacts_content_hash", "generated_artifacts", ["content_hash"])
    op.create_index("ix_generated_artifacts_created_at", "generated_artifacts", ["created_at"])
    op.create_index(
        "uq_generated_artifacts_latest_single",
        "generated_artifacts",
        ["document_version_id", "artifact_type"],
        unique=True,
        postgresql_where=sa.text("is_latest IS TRUE AND document_version_id IS NOT NULL"),
    )
    op.create_index(
        "uq_generated_artifacts_version_type_gen",
        "generated_artifacts",
        ["document_version_id", "artifact_type", "generation_number"],
        unique=True,
        postgresql_where=sa.text("document_version_id IS NOT NULL"),
    )

    # 19. artifact_document_versions
    op.create_table(
        "artifact_document_versions",
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True, nullable=False),
        sa.Column(
            "artifact_id",
            sa.Uuid(as_uuid=True),
            sa.ForeignKey("generated_artifacts.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "document_version_id",
            sa.Uuid(as_uuid=True),
            sa.ForeignKey("document_versions.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column("inclusion_order", sa.Integer(), nullable=False),
        sa.Column(
            "was_approved_at_generation",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("false"),
        ),
        sa.Column(
            "review_record_id",
            sa.Uuid(as_uuid=True),
            sa.ForeignKey("review_records.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.UniqueConstraint(
            "artifact_id",
            "document_version_id",
            name="uq_artifact_doc_versions_artifact_version",
        ),
        sa.UniqueConstraint(
            "artifact_id",
            "inclusion_order",
            name="uq_artifact_doc_versions_artifact_order",
        ),
    )
    op.create_index(
        "ix_artifact_document_versions_artifact_id",
        "artifact_document_versions",
        ["artifact_id"],
    )
    op.create_index(
        "ix_artifact_document_versions_document_version_id",
        "artifact_document_versions",
        ["document_version_id"],
    )


def downgrade() -> None:
    """Drop all 19 core tables in reverse dependency order."""
    op.drop_table("artifact_document_versions")
    op.drop_table("generated_artifacts")
    op.drop_table("review_records")
    op.drop_table("classification_sap_tables")
    op.drop_table("classification_transaction_codes")
    op.drop_table("document_classifications")
    op.drop_table("sap_tables")
    op.drop_table("sap_transaction_codes")
    op.drop_table("sap_topics")
    op.drop_table("sap_modules")
    op.drop_table("sap_products")
    op.drop_table("extracted_images")
    op.drop_table("extracted_sections")
    op.drop_table("extracted_contents")
    op.drop_table("processing_history")
    op.drop_table("processing_jobs")
    op.drop_constraint(
        "fk_documents_current_version_composite",
        "documents",
        type_="foreignkey",
    )
    op.drop_table("document_versions")
    op.drop_table("documents")
    op.drop_table("sources")

