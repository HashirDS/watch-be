"""Presidential Watch tables. No rows are inserted: an empty profile is valid.

Revision ID: 0002_presidential_watch
Revises: 0001_baseline
Create Date: 2026-11-24
"""
from alembic import op
import sqlalchemy as sa

revision = "0002_presidential_watch"
down_revision = "0001_baseline"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "watch_profile",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("office_title", sa.String(length=200), nullable=False),
        sa.Column("active", sa.Boolean(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_table(
        "watch_concept",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("label", sa.String(length=120), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_table(
        "watch_phrase",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("profile_id", sa.Integer(), nullable=False),
        sa.Column("phrase", sa.String(length=200), nullable=False),
        sa.Column("script", sa.String(length=8), nullable=False),
        sa.Column("phrase_norm", sa.String(length=200), nullable=False),
        sa.Column("is_primary", sa.Boolean(), nullable=False),
        sa.Column("use_as_tag", sa.Boolean(), nullable=False),
        sa.ForeignKeyConstraint(["profile_id"], ["watch_profile.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_watch_phrase_profile_id", "watch_phrase", ["profile_id"])
    op.create_index("ix_watch_phrase_phrase_norm", "watch_phrase", ["phrase_norm"])
    op.create_table(
        "watch_alias",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("concept_id", sa.Integer(), nullable=False),
        sa.Column("surface", sa.String(length=120), nullable=False),
        sa.Column("script", sa.String(length=8), nullable=False),
        sa.Column("surface_norm", sa.String(length=120), nullable=False),
        sa.ForeignKeyConstraint(["concept_id"], ["watch_concept.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_watch_alias_concept_id", "watch_alias", ["concept_id"])
    op.create_index("ix_watch_alias_surface_norm", "watch_alias", ["surface_norm"])
    op.create_table(
        "watch_cluster",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("window_start", sa.DateTime(), nullable=False),
        sa.Column("window_end", sa.DateTime(), nullable=False),
        sa.Column("label", sa.String(length=200), nullable=False),
        sa.Column("top_terms", sa.JSON(), nullable=False),
        sa.Column("member_count", sa.Integer(), nullable=False),
        sa.Column("distinct_domains", sa.Integer(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_watch_cluster_window_start", "watch_cluster", ["window_start"])
    op.create_table(
        "watch_item",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("source_name", sa.String(length=60), nullable=False),
        sa.Column("source_item_id", sa.String(length=300), nullable=True),
        sa.Column("url", sa.String(length=1000), nullable=False),
        sa.Column("title_raw", sa.Text(), nullable=False),
        sa.Column("title_norm", sa.Text(), nullable=False),
        sa.Column("body_raw", sa.Text(), nullable=True),
        sa.Column("lang", sa.String(length=8), nullable=False),
        sa.Column("published_at", sa.DateTime(), nullable=True),
        sa.Column("first_seen_at", sa.DateTime(), nullable=False),
        sa.Column("matched_phrase_id", sa.Integer(), nullable=True),
        sa.Column("matched_phrase_text", sa.String(length=200), nullable=False),
        sa.Column("matched_field", sa.String(length=8), nullable=False),
        sa.Column("stance", sa.String(length=10), nullable=False),
        sa.Column("stance_confidence", sa.Float(), nullable=False),
        sa.Column("stance_method", sa.String(length=30), nullable=False),
        sa.Column("domain_or_account", sa.String(length=200), nullable=False),
        sa.Column("cluster_id", sa.Integer(), nullable=True),
        sa.ForeignKeyConstraint(["matched_phrase_id"], ["watch_phrase.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["cluster_id"], ["watch_cluster.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("url"),
    )
    for column in ("source_name", "lang", "published_at", "first_seen_at", "stance"):
        op.create_index(f"ix_watch_item_{column}", "watch_item", [column])
    op.create_table(
        "watch_keyword_window",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("window_start", sa.DateTime(), nullable=False),
        sa.Column("window_end", sa.DateTime(), nullable=False),
        sa.Column("term", sa.String(length=160), nullable=False),
        sa.Column("term_norm", sa.String(length=160), nullable=False),
        sa.Column("script", sa.String(length=8), nullable=False),
        sa.Column("count", sa.Integer(), nullable=False),
        sa.Column("distinct_sources", sa.Integer(), nullable=False),
        sa.Column("concept_id", sa.Integer(), nullable=True),
        sa.ForeignKeyConstraint(["concept_id"], ["watch_concept.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("window_start", "term_norm", name="uq_watch_kw_window_term"),
    )
    op.create_index("ix_watch_keyword_window_window_start", "watch_keyword_window", ["window_start"])
    op.create_table(
        "watch_fetch_log",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("source_name", sa.String(length=60), nullable=False),
        sa.Column("started_at", sa.DateTime(), nullable=False),
        sa.Column("finished_at", sa.DateTime(), nullable=True),
        sa.Column("status", sa.String(length=10), nullable=False),
        sa.Column("http_status", sa.Integer(), nullable=True),
        sa.Column("items_fetched", sa.Integer(), nullable=False),
        sa.Column("items_matched", sa.Integer(), nullable=False),
        sa.Column("error_text", sa.Text(), nullable=True),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_watch_fetch_log_source_name", "watch_fetch_log", ["source_name"])
    op.create_index("ix_watch_fetch_log_started_at", "watch_fetch_log", ["started_at"])


def downgrade():
    op.drop_table("watch_fetch_log")
    op.drop_table("watch_keyword_window")
    op.drop_table("watch_item")
    op.drop_table("watch_cluster")
    op.drop_table("watch_alias")
    op.drop_table("watch_phrase")
    op.drop_table("watch_concept")
    op.drop_table("watch_profile")
