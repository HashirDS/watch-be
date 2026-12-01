"""Brings the default database (social_analysis.db) up to the latest migration.

Before migrations existed the app used db.create_all(). A database made that way has
the baseline tables but no alembic_version row, so it is stamped at the baseline and
then upgraded. The youtube and trends binds are still created with create_all().
"""
import os

from flask_migrate import Migrate, stamp, upgrade
from sqlalchemy import inspect

from .db import db

MIGRATIONS_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "migrations")
BASELINE = "0001_baseline"
BASELINE_TABLES = ("sentiment_snapshot", "social_posts", "users", "dashboard_state")

migrate = Migrate(directory=MIGRATIONS_DIR, render_as_batch=True)


def upgrade_schema(app):
    with app.app_context():
        tables = set(inspect(db.engine).get_table_names())
        if "alembic_version" not in tables and tables & set(BASELINE_TABLES):
            # Pre-migration database: add any baseline table an older build never made.
            missing = [db.metadata.tables[name] for name in BASELINE_TABLES if name not in tables]
            if missing:
                db.metadata.create_all(db.engine, tables=missing)
            stamp(directory=MIGRATIONS_DIR, revision=BASELINE)
        upgrade(directory=MIGRATIONS_DIR)
        db.create_all(bind_key=["youtube", "trends"])
