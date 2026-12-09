"""add purchase notes"""
from alembic import op
import sqlalchemy as sa

revision = "a8b9c0d1e2f3"
down_revision = "z7c8d9e0f1a2"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "purchase_notes",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("enterprise_id", sa.Integer(), sa.ForeignKey("enterprises.id", ondelete="CASCADE"), nullable=False),
        sa.Column("supplier_id", sa.Integer(), sa.ForeignKey("fournisseurs.id", ondelete="SET NULL"), nullable=True),
        sa.Column("supplier_name", sa.String(length=180), nullable=True),
        sa.Column("product_name", sa.String(length=180), nullable=False),
        sa.Column("quantity", sa.Integer(), nullable=False),
        sa.Column("characteristics", sa.Text(), nullable=True),
        sa.Column("comment", sa.Text(), nullable=True),
        sa.Column("supplier_address", sa.String(length=500), nullable=True),
        sa.Column("stock_product_id", sa.Integer(), sa.ForeignKey("produits.id", ondelete="SET NULL"), nullable=True),
        sa.Column("stock_added_at", sa.DateTime(), nullable=True),
        sa.Column("ordered_at", sa.DateTime(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
    )
    op.create_index("ix_purchase_notes_enterprise_id", "purchase_notes", ["enterprise_id"])
    op.create_index("ix_purchase_notes_enterprise_date", "purchase_notes", ["enterprise_id", "ordered_at"])


def downgrade():
    op.drop_index("ix_purchase_notes_enterprise_date", table_name="purchase_notes")
    op.drop_index("ix_purchase_notes_enterprise_id", table_name="purchase_notes")
    op.drop_table("purchase_notes")
