"""Public engagement counts on social items (Mastodon, Bluesky, YouTube).

likes / shares / replies / views as the platform reports them; NULL when it gives none.
metrics_at is when they were last read (they are refreshed while the item stays in results).

Revision ID: 0005_watch_item_engagement
Revises: 0004_watch_item_tone
Create Date: 2026-11-24
"""
from alembic import op
import sqlalchemy as sa

revision = "0005_watch_item_engagement"
down_revision = "0004_watch_item_tone"
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table("watch_item") as batch:
        for name in ("likes", "shares", "replies", "views"):
            batch.add_column(sa.Column(name, sa.Integer(), nullable=True))
        batch.add_column(sa.Column("metrics_at", sa.DateTime(), nullable=True))


def downgrade():
    with op.batch_alter_table("watch_item") as batch:
        for name in ("metrics_at", "views", "replies", "shares", "likes"):
            batch.drop_column(name)
