"""Headline sentiment on watch_item, separate from stance.

Revision ID: 0003_watch_item_sentiment
Revises: 0002_presidential_watch
Create Date: 2026-11-24
"""
from alembic import op
import sqlalchemy as sa

revision = "0003_watch_item_sentiment"
down_revision = "0002_presidential_watch"
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table("watch_item") as batch:
        batch.add_column(sa.Column("sentiment", sa.String(length=10), nullable=True))
        batch.add_column(sa.Column("sentiment_method", sa.String(length=30), nullable=True))
        batch.create_index("ix_watch_item_sentiment", ["sentiment"])


def downgrade():
    with op.batch_alter_table("watch_item") as batch:
        batch.drop_index("ix_watch_item_sentiment")
        batch.drop_column("sentiment_method")
        batch.drop_column("sentiment")
