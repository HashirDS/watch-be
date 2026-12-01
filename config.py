"""Central configuration helpers (all values come from environment / .env)."""
import os

BASE_DIR = os.path.abspath(os.path.dirname(__file__))


def data_dir() -> str:
    """Folder that holds the SQLite files. Override with DATA_DIR (used by tests)."""
    return os.getenv("DATA_DIR") or BASE_DIR


def db_uri(name: str) -> str:
    return f"sqlite:///{os.path.join(data_dir(), name)}"


def database_config() -> dict:
    return {
        "SQLALCHEMY_DATABASE_URI": db_uri("social_analysis.db"),
        "SQLALCHEMY_BINDS": {
            "youtube": db_uri("youtube_analysis.db"),
            "trends": db_uri("trends_analysis.db"),
        },
        "SQLALCHEMY_TRACK_MODIFICATIONS": False,
    }


def env_int(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, default))
    except (TypeError, ValueError):
        return default


def env_bool(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in ("1", "true", "yes", "on")


def cors_origins() -> list:
    raw = os.getenv("CORS_ORIGINS", "http://localhost:4173,http://127.0.0.1:4173")
    return [o.strip() for o in raw.split(",") if o.strip()]


def trend_fast_volume() -> int:
    return env_int("TREND_FAST_VOLUME", 10_000)


def trend_volatile_volume() -> int:
    return env_int("TREND_VOLATILE_VOLUME", 50_000)


def speed_for_volume(count: int) -> str:
    if count >= trend_volatile_volume():
        return "VOLATILE"
    if count >= trend_fast_volume():
        return "FAST"
    return "STABLE"
