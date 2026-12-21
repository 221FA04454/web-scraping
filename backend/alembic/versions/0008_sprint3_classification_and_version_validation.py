"""Sprint 3 classification, review provenance, and version validation schema extensions.

Revision ID: 0008
Revises: 0007
Create Date: 2026-12-21 15:45:00.000000
"""

from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision: str = "0008"
down_revision: str | Sequence[str] | None = "0007"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

JSONType = sa.JSON().with_variant(postgresql.JSONB(), "postgresql")


def upgrade() -> None:
    """Extend document_topics, document_classifications, and documents for Sprint 3."""
    # 1. Extend document_topics with mapping_source, confidence, evidence, review_status, is_verified
    op.add_column(
        "document_topics",
        sa.Column("mapping_source", sa.String(length=32), nullable=False, server_default="user_selected"),
    )
    op.add_column("document_topics", sa.Column("confidence_score", sa.Float(), nullable=True))
    op.add_column(
        "document_topics",
        sa.Column("evidence_json", JSONType, nullable=False, server_default="{}"),
    )
    op.add_column(
        "document_topics",
        sa.Column("review_status", sa.String(length=32), nullable=False, server_default="pending"),
    )
    op.add_column(
        "document_topics",
        sa.Column("is_verified", sa.Boolean(), nullable=False, server_default=sa.false()),
    )
    op.drop_constraint("uq_document_topics_doc_topic", "document_topics", type_="unique")
    op.create_unique_constraint(
        "uq_document_topics_doc_topic_source",
        "document_topics",
        ["document_id", "topic_id", "mapping_source"],
    )

    # 2. Extend document_classifications
    op.add_column(
        "document_classifications",
        sa.Column("release_id", sa.Uuid(as_uuid=True), nullable=True),
    )
    op.add_column(
        "document_classifications",
        sa.Column("document_category", sa.String(length=64), nullable=True),
    )
    op.add_column(
        "document_classifications",
        sa.Column("classification_method", sa.String(length=64), nullable=False, server_default="rule_based_v1"),
    )
    op.add_column(
        "document_classifications",
        sa.Column("evidence_json", JSONType, nullable=False, server_default="{}"),
    )
    op.add_column(
        "document_classifications",
        sa.Column("analysis_json", JSONType, nullable=False, server_default="{}"),
    )
    op.create_foreign_key(
        "fk_document_classifications_release_id",
        "document_classifications",
        "sap_releases",
        ["release_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.create_index("ix_document_classifications_release_id", "document_classifications", ["release_id"])

    # 3. Extend documents
    op.add_column(
        "documents",
        sa.Column("analysis_status", sa.String(length=32), nullable=False, server_default="pending"),
    )
    op.add_column(
        "documents",
        sa.Column("supersedes_document_id", sa.Uuid(as_uuid=True), nullable=True),
    )
    op.add_column(
        "documents",
        sa.Column("version_conflict_status", sa.String(length=32), nullable=False, server_default="none"),
    )
    op.add_column(
        "documents",
        sa.Column("version_conflict_details", sa.Text(), nullable=True),
    )
    op.create_foreign_key(
        "fk_documents_supersedes_document_id",
        "documents",
        "documents",
        ["supersedes_document_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.create_index("ix_documents_analysis_status", "documents", ["analysis_status"])


def downgrade() -> None:
    """Revert Sprint 3 schema extensions."""
    op.drop_index("ix_documents_analysis_status", table_name="documents")
    op.drop_constraint("fk_documents_supersedes_document_id", "documents", type_="foreignkey")
    op.drop_column("documents", "version_conflict_details")
    op.drop_column("documents", "version_conflict_status")
    op.drop_column("documents", "supersedes_document_id")
    op.drop_column("documents", "analysis_status")

    op.drop_index("ix_document_classifications_release_id", table_name="document_classifications")
    op.drop_constraint("fk_document_classifications_release_id", "document_classifications", type_="foreignkey")
    op.drop_column("document_classifications", "analysis_json")
    op.drop_column("document_classifications", "evidence_json")
    op.drop_column("document_classifications", "classification_method")
    op.drop_column("document_classifications", "document_category")
    op.drop_column("document_classifications", "release_id")

    op.drop_constraint("uq_document_topics_doc_topic_source", "document_topics", type_="unique")
    op.create_unique_constraint("uq_document_topics_doc_topic", "document_topics", ["document_id", "topic_id"])
    op.drop_column("document_topics", "is_verified")
    op.drop_column("document_topics", "review_status")
    op.drop_column("document_topics", "evidence_json")
    op.drop_column("document_topics", "confidence_score")
    op.drop_column("document_topics", "mapping_source")

