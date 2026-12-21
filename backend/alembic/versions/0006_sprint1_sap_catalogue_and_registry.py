"""Sprint 1 SAP product catalogue, releases, topics, and source registry.

Revision ID: 0006
Revises: 0005
Create Date: 2026-12-21 15:10:00.000000
"""

from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa

revision: str = "0006"
down_revision: str | Sequence[str] | None = "0005"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Create sap_releases, source_releases, source_topics and extend sap_topics & sources."""
    # 1. Create sap_releases
    op.create_table(
        "sap_releases",
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True, nullable=False),
        sa.Column("product_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("code", sa.String(length=64), nullable=False),
        sa.Column("name", sa.String(length=255), nullable=False),
        sa.Column("release_year", sa.Integer(), nullable=True),
        sa.Column("is_default", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.true()),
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
        sa.UniqueConstraint("product_id", "code", name="uq_sap_releases_product_code"),
    )
    op.create_index("ix_sap_releases_product_id", "sap_releases", ["product_id"])

    # 2. Extend sap_topics with product_id, release_id, topic_type, sort_order
    op.add_column("sap_topics", sa.Column("product_id", sa.Uuid(as_uuid=True), nullable=True))
    op.add_column("sap_topics", sa.Column("release_id", sa.Uuid(as_uuid=True), nullable=True))
    op.add_column(
        "sap_topics",
        sa.Column("topic_type", sa.String(length=32), nullable=False, server_default="topic"),
    )
    op.add_column(
        "sap_topics",
        sa.Column("sort_order", sa.Integer(), nullable=False, server_default="0"),
    )
    op.create_foreign_key(
        "fk_sap_topics_product_id",
        "sap_topics",
        "sap_products",
        ["product_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.create_foreign_key(
        "fk_sap_topics_release_id",
        "sap_topics",
        "sap_releases",
        ["release_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.create_index("ix_sap_topics_product_id", "sap_topics", ["product_id"])
    op.create_index("ix_sap_topics_release_id", "sap_topics", ["release_id"])

    # 3. Extend sources with product_id, acquisition_method, access_status, timestamps
    op.add_column("sources", sa.Column("product_id", sa.Uuid(as_uuid=True), nullable=True))
    op.add_column(
        "sources",
        sa.Column(
            "acquisition_method",
            sa.String(length=32),
            nullable=False,
            server_default="web_crawl",
        ),
    )
    op.add_column(
        "sources",
        sa.Column(
            "access_status",
            sa.String(length=32),
            nullable=False,
            server_default="unknown",
        ),
    )
    op.add_column(
        "sources",
        sa.Column("last_validated_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "sources",
        sa.Column("last_collected_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_foreign_key(
        "fk_sources_product_id",
        "sources",
        "sap_products",
        ["product_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.create_index("ix_sources_product_id", "sources", ["product_id"])

    # 4. Create source_releases join table
    op.create_table(
        "source_releases",
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True, nullable=False),
        sa.Column("source_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("release_id", sa.Uuid(as_uuid=True), nullable=False),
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
        sa.ForeignKeyConstraint(["release_id"], ["sap_releases.id"], ondelete="CASCADE"),
        sa.UniqueConstraint("source_id", "release_id", name="uq_source_releases_source_release"),
    )
    op.create_index("ix_source_releases_source_id", "source_releases", ["source_id"])
    op.create_index("ix_source_releases_release_id", "source_releases", ["release_id"])

    # 5. Create source_topics join table
    op.create_table(
        "source_topics",
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True, nullable=False),
        sa.Column("source_id", sa.Uuid(as_uuid=True), nullable=False),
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
        sa.ForeignKeyConstraint(["source_id"], ["sources.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["topic_id"], ["sap_topics.id"], ondelete="CASCADE"),
        sa.UniqueConstraint("source_id", "topic_id", name="uq_source_topics_source_topic"),
    )
    op.create_index("ix_source_topics_source_id", "source_topics", ["source_id"])
    op.create_index("ix_source_topics_topic_id", "source_topics", ["topic_id"])


def downgrade() -> None:
    """Revert Sprint 1 catalogue and source registry schema changes."""
    op.drop_index("ix_source_topics_topic_id", table_name="source_topics")
    op.drop_index("ix_source_topics_source_id", table_name="source_topics")
    op.drop_table("source_topics")

    op.drop_index("ix_source_releases_release_id", table_name="source_releases")
    op.drop_index("ix_source_releases_source_id", table_name="source_releases")
    op.drop_table("source_releases")

    op.drop_index("ix_sources_product_id", table_name="sources")
    op.drop_constraint("fk_sources_product_id", "sources", type_="foreignkey")
    op.drop_column("sources", "last_collected_at")
    op.drop_column("sources", "last_validated_at")
    op.drop_column("sources", "access_status")
    op.drop_column("sources", "acquisition_method")
    op.drop_column("sources", "product_id")

    op.drop_index("ix_sap_topics_release_id", table_name="sap_topics")
    op.drop_index("ix_sap_topics_product_id", table_name="sap_topics")
    op.drop_constraint("fk_sap_topics_release_id", "sap_topics", type_="foreignkey")
    op.drop_constraint("fk_sap_topics_product_id", "sap_topics", type_="foreignkey")
    op.drop_column("sap_topics", "sort_order")
    op.drop_column("sap_topics", "topic_type")
    op.drop_column("sap_topics", "release_id")
    op.drop_column("sap_topics", "product_id")

    op.drop_index("ix_sap_releases_product_id", table_name="sap_releases")
    op.drop_table("sap_releases")

