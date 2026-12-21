"""Sprint 2 topic-based collection workflow schema extensions.

Revision ID: 0007
Revises: 0006
Create Date: 2026-12-21 15:30:00.000000
"""

from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa

revision: str = "0007"
down_revision: str | Sequence[str] | None = "0006"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Add product/release/topic provenance to documents and create document_topics."""
    op.add_column("documents", sa.Column("product_id", sa.Uuid(as_uuid=True), nullable=True))
    op.add_column("documents", sa.Column("release_id", sa.Uuid(as_uuid=True), nullable=True))
    op.add_column("documents", sa.Column("topic_id", sa.Uuid(as_uuid=True), nullable=True))
    op.add_column("documents", sa.Column("acquisition_method", sa.String(length=32), nullable=True))

    op.create_foreign_key(
        "fk_documents_product_id", "documents", "sap_products", ["product_id"], ["id"], ondelete="SET NULL"
    )
    op.create_foreign_key(
        "fk_documents_release_id", "documents", "sap_releases", ["release_id"], ["id"], ondelete="SET NULL"
    )
    op.create_foreign_key(
        "fk_documents_topic_id", "documents", "sap_topics", ["topic_id"], ["id"], ondelete="SET NULL"
    )
    op.create_index("ix_documents_product_id", "documents", ["product_id"])
    op.create_index("ix_documents_release_id", "documents", ["release_id"])
    op.create_index("ix_documents_topic_id", "documents", ["topic_id"])

    op.create_table(
        "document_topics",
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True, nullable=False),
        sa.Column("document_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("topic_id", sa.Uuid(as_uuid=True), nullable=False),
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
        sa.ForeignKeyConstraint(["document_id"], ["documents.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["topic_id"], ["sap_topics.id"], ondelete="CASCADE"),
        sa.UniqueConstraint("document_id", "topic_id", name="uq_document_topics_doc_topic"),
    )
    op.create_index("ix_document_topics_document_id", "document_topics", ["document_id"])
    op.create_index("ix_document_topics_topic_id", "document_topics", ["topic_id"])


def downgrade() -> None:
    """Revert Sprint 2 document_topics and document provenance columns."""
    op.drop_index("ix_document_topics_topic_id", table_name="document_topics")
    op.drop_index("ix_document_topics_document_id", table_name="document_topics")
    op.drop_table("document_topics")

    op.drop_index("ix_documents_topic_id", table_name="documents")
    op.drop_index("ix_documents_release_id", table_name="documents")
    op.drop_index("ix_documents_product_id", table_name="documents")
    op.drop_constraint("fk_documents_topic_id", "documents", type_="foreignkey")
    op.drop_constraint("fk_documents_release_id", "documents", type_="foreignkey")
    op.drop_constraint("fk_documents_product_id", "documents", type_="foreignkey")
    op.drop_column("documents", "acquisition_method")
    op.drop_column("documents", "topic_id")
    op.drop_column("documents", "release_id")
    op.drop_column("documents", "product_id")

