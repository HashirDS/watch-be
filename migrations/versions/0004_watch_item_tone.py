"""Tone of each matched item toward the office-holder (mockery / criticism / praise / neutral).

Separate from stance (operator cue lists) and sentiment (headline polarity). Filled by
services/president/tone.py: the local LLM when configured, plus an operator mockery word list.

Revision ID: 0004_watch_item_tone
Revises: 0003_watch_item_sentiment
Create Date: 2026-11-24
"""
from alembic import op
import sqlalchemy as sa

revision = "0004_watch_item_tone"
down_revision = "0003_watch_item_sentiment"
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table("watch_item") as batch:
        batch.add_column(sa.Column("tone", sa.String(length=12), nullable=True))
        batch.add_column(sa.Column("tone_method", sa.String(length=40), nullable=True))
        batch.add_column(sa.Column("tone_reason", sa.String(length=200), nullable=True))
        batch.add_column(sa.Column("mockery_cues", sa.String(length=200), nullable=True))
        batch.create_index("ix_watch_item_tone", ["tone"])


def downgrade():
    with op.batch_alter_table("watch_item") as batch:
        batch.drop_index("ix_watch_item_tone")
        batch.drop_column("mockery_cues")
        batch.drop_column("tone_reason")
        batch.drop_column("tone_method")
        batch.drop_column("tone")
