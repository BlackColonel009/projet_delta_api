"""allow hosted or external app update delivery"""
from alembic import op
import sqlalchemy as sa

revision = "c0d1e2f3a4b5"
down_revision = "b9c0d1e2f3a4"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column(
        "app_download_settings",
        sa.Column("download_mode", sa.String(length=16), nullable=False, server_default="external"),
    )


def downgrade():
    op.drop_column("app_download_settings", "download_mode")
