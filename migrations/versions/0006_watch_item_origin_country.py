"""Country of the outlet that published each item (NULL for social platforms / not known).

Revision ID: 0006_watch_item_origin_country
Revises: 0005_watch_item_engagement
Create Date: 2026-11-24
"""
from alembic import op
import sqlalchemy as sa

revision = "0006_watch_item_origin_country"
down_revision = "0005_watch_item_engagement"
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table("watch_item") as batch:
        batch.add_column(sa.Column("origin_country", sa.String(length=40), nullable=True))
        batch.create_index("ix_watch_item_origin_country", ["origin_country"])


def downgrade():
    with op.batch_alter_table("watch_item") as batch:
        batch.drop_index("ix_watch_item_origin_country")
        batch.drop_column("origin_country")
