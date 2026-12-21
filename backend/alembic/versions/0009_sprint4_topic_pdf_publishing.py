"""Sprint 4 topic-based PDF publishing schema extensions.

Revision ID: 0009
Revises: 0008
Create Date: 2026-12-21 16:20:00.000000
"""

from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa

revision: str = "0009"
down_revision: str | Sequence[str] | None = "0008"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Add product_id, release_id, and topic_id FKs to generated_artifacts."""
    op.add_column("generated_artifacts", sa.Column("product_id", sa.Uuid(as_uuid=True), nullable=True))
    op.add_column("generated_artifacts", sa.Column("release_id", sa.Uuid(as_uuid=True), nullable=True))
    op.add_column("generated_artifacts", sa.Column("topic_id", sa.Uuid(as_uuid=True), nullable=True))

    op.create_foreign_key(
        "fk_generated_artifacts_product_id",
        "generated_artifacts",
        "sap_products",
        ["product_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.create_foreign_key(
        "fk_generated_artifacts_release_id",
        "generated_artifacts",
        "sap_releases",
        ["release_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.create_foreign_key(
        "fk_generated_artifacts_topic_id",
        "generated_artifacts",
        "sap_topics",
        ["topic_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.create_index("ix_generated_artifacts_product_id", "generated_artifacts", ["product_id"])
    op.create_index("ix_generated_artifacts_release_id", "generated_artifacts", ["release_id"])
    op.create_index("ix_generated_artifacts_topic_id", "generated_artifacts", ["topic_id"])


def downgrade() -> None:
    """Revert Sprint 4 generated_artifacts extensions."""
    op.drop_index("ix_generated_artifacts_topic_id", table_name="generated_artifacts")
    op.drop_index("ix_generated_artifacts_release_id", table_name="generated_artifacts")
    op.drop_index("ix_generated_artifacts_product_id", table_name="generated_artifacts")
    op.drop_constraint("fk_generated_artifacts_topic_id", "generated_artifacts", type_="foreignkey")
    op.drop_constraint("fk_generated_artifacts_release_id", "generated_artifacts", type_="foreignkey")
    op.drop_constraint("fk_generated_artifacts_product_id", "generated_artifacts", type_="foreignkey")
    op.drop_column("generated_artifacts", "topic_id")
    op.drop_column("generated_artifacts", "release_id")
    op.drop_column("generated_artifacts", "product_id")

