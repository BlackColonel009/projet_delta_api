"""Shared alarm weekdays and vibration; preserve existing daily alarms."""
from alembic import op
import sqlalchemy as sa

revision = "f4d5e6f7a8b9"
down_revision = "e2f3a4b5c6d7"
branch_labels = depends_on = None


def upgrade():
    op.add_column("users", sa.Column("daily_report_weekdays", sa.Integer(), nullable=False, server_default="127"))
    op.add_column("users", sa.Column("daily_report_vibrate", sa.Boolean(), nullable=False, server_default=sa.false()))
    op.add_column("users", sa.Column("daily_report_reset_revision", sa.Integer(), nullable=False, server_default="0"))


def downgrade():
    for name in ("daily_report_reset_revision", "daily_report_vibrate", "daily_report_weekdays"):
        op.drop_column("users", name)
