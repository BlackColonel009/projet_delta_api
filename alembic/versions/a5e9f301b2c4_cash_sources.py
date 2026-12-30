"""Optional cash allocations. Existing expenses stay in general cash."""
from alembic import op
import sqlalchemy as sa

revision = "a5e9f301b2c4"
down_revision = "f4d5e6f7a8b9"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table("cash_envelopes",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("enterprise_id", sa.Integer(), sa.ForeignKey("enterprises.id", ondelete="CASCADE"), nullable=False),
        sa.Column("name", sa.String(90), nullable=False),
        sa.Column("amount", sa.Numeric(16, 2), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False))
    op.create_index("ix_cash_envelopes_enterprise_id","cash_envelopes",["enterprise_id"])
    with op.batch_alter_table("depenses") as batch:
        for key, table in (("payment_id","paiements"),("envelope_id","cash_envelopes")):
            batch.add_column(sa.Column(key, sa.Integer()))
            batch.create_foreign_key("fk_depenses_"+key, table, [key], ["id"])
            batch.create_index("ix_depenses_"+key,[key])
        batch.create_check_constraint("ck_expense_one_source","payment_id IS NULL OR envelope_id IS NULL")


def downgrade():
    with op.batch_alter_table("depenses") as batch:
        batch.drop_constraint("ck_expense_one_source", type_="check")
        for key in ("payment_id","envelope_id"):
            batch.drop_index("ix_depenses_"+key)
            batch.drop_constraint("fk_depenses_"+key, type_="foreignkey")
            batch.drop_column(key)
    op.drop_table("cash_envelopes")
