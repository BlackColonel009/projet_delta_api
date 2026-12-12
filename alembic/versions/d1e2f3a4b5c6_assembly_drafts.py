"""Unit-specific stock assemblies; no existing stock is modified."""
from alembic import op
import sqlalchemy as sa

revision = "d1e2f3a4b5c6"
down_revision = "c0d1e2f3a4b5"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "stock_assemblies",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("enterprise_id", sa.Integer(), sa.ForeignKey("enterprises.id", ondelete="CASCADE"), nullable=False),
        sa.Column("target_unit_id", sa.Integer(), nullable=False),
        sa.Column("component_unit_ids", sa.JSON(), nullable=False),
        sa.Column("snapshot", sa.JSON(), nullable=False),
        sa.Column("status", sa.String(20), nullable=False, server_default="draft"),
        sa.Column("notes", sa.Text()),
        sa.Column("created_by_name", sa.String(180), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("validated_at", sa.DateTime()),
        sa.Column("cancelled_at", sa.DateTime()),
        sa.CheckConstraint("status IN ('draft', 'validated', 'cancelled')", name="ck_stock_assemblies_status"),
    )
    op.create_index("ix_stock_assemblies_enterprise_id", "stock_assemblies", ["enterprise_id"])
    op.create_table("stock_assembly_units",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("assembly_id", sa.Integer(), sa.ForeignKey("stock_assemblies.id", ondelete="CASCADE"), nullable=False),
        sa.Column("unit_id", sa.Integer(), nullable=False),
        sa.Column("product_id", sa.Integer(), nullable=False),
        sa.UniqueConstraint("assembly_id", "unit_id", name="uq_stock_assembly_unit"))
    for column in ("assembly_id", "unit_id", "product_id"):
        op.create_index("ix_stock_assembly_units_" + column, "stock_assembly_units", [column])


def downgrade():
    op.drop_table("stock_assembly_units")
    op.drop_table("stock_assemblies")
