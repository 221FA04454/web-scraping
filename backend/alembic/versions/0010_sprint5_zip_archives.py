"""Sprint 5 ZIP archive management table.

Revision ID: 0010
Revises: 0009
Create Date: 2026-12-21 16:35:00.000000
"""

from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision: str = "0010"
down_revision: str | Sequence[str] | None = "0009"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

JSONType = sa.JSON().with_variant(postgresql.JSONB(), "postgresql")


def upgrade() -> None:
    """Create published_archives table."""
    op.create_table(
        "published_archives",
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True, nullable=False),
        sa.Column("product_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("release_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("publishing_job_id", sa.Uuid(as_uuid=True), nullable=True),
        sa.Column("archive_job_id", sa.Uuid(as_uuid=True), nullable=True),
        sa.Column("title", sa.String(length=512), nullable=False),
        sa.Column("file_name", sa.String(length=512), nullable=False),
        sa.Column("storage_key", sa.String(length=1024), nullable=False, server_default=""),
        sa.Column("status", sa.String(length=32), nullable=False, server_default="queued"),
        sa.Column("included_artifact_ids", JSONType, nullable=False, server_default="[]"),
        sa.Column("excluded_artifacts", JSONType, nullable=False, server_default="[]"),
        sa.Column("included_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("failed_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("byte_size", sa.BigInteger(), nullable=False, server_default="0"),
        sa.Column("content_hash", sa.String(length=64), nullable=False, server_default=""),
        sa.Column("error_message", sa.Text(), nullable=True),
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
        sa.ForeignKeyConstraint(["product_id"], ["sap_products.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["release_id"], ["sap_releases.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["publishing_job_id"], ["processing_jobs.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["archive_job_id"], ["processing_jobs.id"], ondelete="SET NULL"),
    )
    op.create_index("ix_published_archives_product_id", "published_archives", ["product_id"])
    op.create_index("ix_published_archives_release_id", "published_archives", ["release_id"])
    op.create_index("ix_published_archives_publishing_job_id", "published_archives", ["publishing_job_id"])
    op.create_index("ix_published_archives_archive_job_id", "published_archives", ["archive_job_id"])
    op.create_index("ix_published_archives_status", "published_archives", ["status"])


def downgrade() -> None:
    """Drop published_archives table."""
    op.drop_index("ix_published_archives_status", table_name="published_archives")
    op.drop_index("ix_published_archives_archive_job_id", table_name="published_archives")
    op.drop_index("ix_published_archives_publishing_job_id", table_name="published_archives")
    op.drop_index("ix_published_archives_release_id", table_name="published_archives")
    op.drop_index("ix_published_archives_product_id", table_name="published_archives")
    op.drop_table("published_archives")

