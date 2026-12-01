import os
import sys
import tempfile

import pytest

# Configure the app BEFORE it is imported: temp databases, no background workers.
_TMP = tempfile.mkdtemp(prefix="pulseint-tests-")
os.environ["DATA_DIR"] = _TMP
os.environ["START_WORKERS"] = "false"
os.environ["AUTH_REQUIRED"] = "true"
os.environ["SECRET_KEY"] = "test-secret-key"
os.environ["ADMIN_USERNAME"] = "tester"
os.environ["ADMIN_PASSWORD"] = "correct-horse-battery"
os.environ["ADMIN_ROLE"] = "strategic"
os.environ["GROQ_API_KEY"] = ""
os.environ["GEMINI_API_KEY"] = ""
# Tests never reach a real model, local or online; each test that needs one fakes it.
for _name in ("PRESIDENT_LLM_URL", "PRESIDENT_LLM_PROVIDER", "PRESIDENT_LLM_API_KEY", "PRESIDENT_LLM_API_URL",
              "OPENAI_API_KEY", "OPENROUTER_API_KEY", "DEEPSEEK_API_KEY", "MISTRAL_API_KEY", "TOGETHER_API_KEY"):
    os.environ[_name] = ""
os.environ["CORS_ORIGINS"] = "http://localhost:4173"
# Fixture replays never fetch robots.txt; tests/test_president_robots.py covers the guard.
os.environ["PRESIDENT_RESPECT_ROBOTS"] = "false"
# Never call the real local LLM from tests (tone tests mock it explicitly).
os.environ["PRESIDENT_LLM_URL"] = ""

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from app import app as flask_app  # noqa: E402
from api.auth import reset_rate_limit  # noqa: E402
from database.db import db  # noqa: E402
from database.models import (  # noqa: E402
    DashboardState, SentimentSnapshot, SocialPost, TrendingTrend, TrendPoint, TrendRank, YouTubeNews,
    WatchAlias, WatchCluster, WatchConcept, WatchFetchLog, WatchItem, WatchKeywordWindow,
    WatchPhrase, WatchProfile,
)
from api.world_monitor import reset_wm_cache  # noqa: E402
from services import gdelt as gdelt_client  # noqa: E402
from services import live_sources, sources  # noqa: E402
from services.metadata import sync_metadata  # noqa: E402


@pytest.fixture()
def app():
    flask_app.config.update(TESTING=True)
    with flask_app.app_context():
        for model in (
            SocialPost, TrendingTrend, TrendPoint, TrendRank, SentimentSnapshot, YouTubeNews, DashboardState,
            WatchItem, WatchKeywordWindow, WatchCluster, WatchFetchLog, WatchAlias, WatchConcept,
            WatchPhrase, WatchProfile,
        ):
            model.query.delete()
        db.session.commit()
        sync_metadata.update({
            "live_hashtags": [], "live_hashtags_refreshed_at": None, "live_hashtag_entries": [],
            "live_hashtag_volumes": {}, "spike_alerts": [], "spike_alert_total": 0, "high_volume_total": 0,
        })
        sources.reset()
        live_sources.clear_cache()
        gdelt_client.reset_gdelt_throttle()
        reset_wm_cache()
        reset_rate_limit()
        yield flask_app
        db.session.rollback()


@pytest.fixture()
def client(app):
    return app.test_client()


@pytest.fixture()
def token(client):
    response = client.post("/api/auth/login", json={"username": "tester", "password": "correct-horse-battery"})
    assert response.status_code == 200, response.get_data(as_text=True)
    return response.get_json()["token"]


@pytest.fixture()
def auth(token):
    return {"Authorization": f"Bearer {token}"}
