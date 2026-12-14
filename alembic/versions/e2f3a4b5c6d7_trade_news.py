"""Trade Care announcements and individual read receipts."""
from alembic import op
import sqlalchemy as sa

revision = "e2f3a4b5c6d7"
down_revision = "d1e2f3a4b5c6"
branch_labels = depends_on = None


def upgrade():
    op.create_table("trade_news",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("payload", sa.JSON, nullable=False),
        sa.Column("release", sa.String(32), unique=True),
        sa.Column("published_at", sa.DateTime, index=True),
        sa.Column("revisions", sa.JSON))
    op.create_table("trade_news_reads",
        sa.Column("news_id", sa.Integer, sa.ForeignKey("trade_news.id"), primary_key=True),
        sa.Column("actor", sa.String(64), primary_key=True))


def downgrade():
    op.drop_table("trade_news_reads")
    op.drop_table("trade_news")
