"""Per-collaborator page overrides. NULL inherits the current role."""
from alembic import op
import sqlalchemy as sa

revision = "b6fa0412c3d5"
down_revision = "a5e9f301b2c4"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("sub_users", sa.Column("page_access", sa.JSON(), nullable=True))


def downgrade():
    op.drop_column("sub_users", "page_access")
