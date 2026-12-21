"""Phase 3 PDF generation & publishing schema extensions.

Revision ID: 0005
Revises: 0004
Create Date: 2026-12-21 14:15:00.000000
"""

from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision: str = "0005"
down_revision: str | Sequence[str] | None = "0004"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

JSONType = sa.JSON().with_variant(postgresql.JSONB(), "postgresql")


def upgrade() -> None:
    """Create pdf_templates table and extend generated_artifacts with template & category links."""
    op.create_table(
        "pdf_templates",
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True, nullable=False),
        sa.Column("code", sa.String(length=64), nullable=False),
        sa.Column("name", sa.String(length=255), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("version", sa.String(length=32), nullable=False, server_default="1.0.0"),
        sa.Column("page_size", sa.String(length=16), nullable=False, server_default="A4"),
        sa.Column("margin_top_mm", sa.Float(), nullable=False, server_default="20.0"),
        sa.Column("margin_bottom_mm", sa.Float(), nullable=False, server_default="20.0"),
        sa.Column("margin_left_mm", sa.Float(), nullable=False, server_default="18.0"),
        sa.Column("margin_right_mm", sa.Float(), nullable=False, server_default="18.0"),
        sa.Column("accent_color", sa.String(length=16), nullable=False, server_default="#0F172A"),
        sa.Column("header_text", sa.String(length=255), nullable=True),
        sa.Column("footer_text", sa.String(length=255), nullable=True),
        sa.Column("is_system", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("config_json", JSONType, nullable=False, server_default="{}"),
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
        sa.UniqueConstraint("code", name="uq_pdf_templates_code"),
    )
    op.create_index("ix_pdf_templates_code", "pdf_templates", ["code"])

    op.add_column(
        "generated_artifacts",
        sa.Column("template_id", sa.Uuid(as_uuid=True), nullable=True),
    )
    op.add_column(
        "generated_artifacts",
        sa.Column("template_version", sa.String(length=32), nullable=True),
    )
    op.add_column(
        "generated_artifacts",
        sa.Column("sap_product_category", sa.String(length=64), nullable=True),
    )
    op.create_foreign_key(
        "fk_generated_artifacts_template_id",
        "generated_artifacts",
        "pdf_templates",
        ["template_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.create_index("ix_generated_artifacts_template_id", "generated_artifacts", ["template_id"])
    op.create_index(
        "ix_generated_artifacts_sap_product_category",
        "generated_artifacts",
        ["sap_product_category"],
    )


def downgrade() -> None:
    """Revert Phase 3 PDF template and artifact extensions."""
    op.drop_index("ix_generated_artifacts_sap_product_category", table_name="generated_artifacts")
    op.drop_index("ix_generated_artifacts_template_id", table_name="generated_artifacts")
    op.drop_constraint(
        "fk_generated_artifacts_template_id", "generated_artifacts", type_="foreignkey"
    )
    op.drop_column("generated_artifacts", "sap_product_category")
    op.drop_column("generated_artifacts", "template_version")
    op.drop_column("generated_artifacts", "template_id")

    op.drop_index("ix_pdf_templates_code", table_name="pdf_templates")
    op.drop_table("pdf_templates")

