from flask_sqlalchemy import SQLAlchemy
from sqlalchemy import event

db = SQLAlchemy()


def setup_sqlite(app):
    """Configures SQLite engines for improved concurrency."""

    def _configure_engine(engine):
        @event.listens_for(engine, "connect")
        def set_sqlite_pragma(dbapi_connection, connection_record):
            cursor = dbapi_connection.cursor()
            cursor.execute("PRAGMA journal_mode=WAL")
            cursor.execute("PRAGMA synchronous=NORMAL")
            cursor.execute("PRAGMA busy_timeout=20000")
            cursor.close()

    with app.app_context():
        engines = [db.engine]
        for bind_key in app.config.get('SQLALCHEMY_BINDS', {}) or {}:
            engines.append(db.engines[bind_key])

        for engine in engines:
            _configure_engine(engine)