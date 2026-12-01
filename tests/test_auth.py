import pytest

PROTECTED_GETS = [
    "/api/stats", "/api/global-stats", "/api/overview", "/api/trends", "/api/trending-topics",
    "/api/trending-keywords", "/api/live-hashtags", "/api/hashtag-volumes", "/api/forecasting-hashtags",
    "/api/trendrank-history", "/api/city-activity", "/api/sentiment-history", "/api/recent-spikes",
    "/api/live-monitoring", "/api/mobilization-signals", "/api/world-monitor/bootstrap",
    "/api/trends/timeline", "/api/trends/movers", "/api/trends/sources", "/api/news/latest",
    "/api/health/sources", "/api/auth/me", "/api/world/earthquakes",
]


@pytest.mark.parametrize("path", PROTECTED_GETS)
def test_every_data_route_rejects_anonymous_calls(client, path):
    response = client.get(path)
    assert response.status_code == 401
    assert response.get_json() == {"error": "Authentication required"}


def test_protected_posts_reject_anonymous_calls(client):
    assert client.post("/api/reports/generate-report", json={}).status_code == 401
    assert client.post("/api/analyze-situation", data={"text": "x"}).status_code == 401


def test_health_is_public(client):
    response = client.get("/api/health")
    assert response.status_code == 200 and response.get_json()["status"] == "ok"


def test_login_success_returns_token_and_role(client):
    response = client.post("/api/auth/login", json={"username": "tester", "password": "correct-horse-battery"})
    body = response.get_json()
    assert response.status_code == 200
    assert body["user"] == {"username": "tester", "role": "strategic"}
    assert body["token"] and body["expires_in"] > 0


def test_login_rejects_wrong_password_and_missing_fields(client):
    assert client.post("/api/auth/login", json={"username": "tester", "password": "nope"}).status_code == 401
    assert client.post("/api/auth/login", json={"username": "ghost", "password": "x"}).status_code == 401
    assert client.post("/api/auth/login", json={"username": "tester"}).status_code == 400
    assert client.post("/api/auth/login", data="not json").status_code == 400


def test_login_locks_after_repeated_failures(client):
    for _ in range(8):
        assert client.post("/api/auth/login", json={"username": "tester", "password": "bad"}).status_code == 401
    locked = client.post("/api/auth/login", json={"username": "tester", "password": "correct-horse-battery"})
    assert locked.status_code == 429


def test_token_grants_access_and_identifies_user(client, auth):
    assert client.get("/api/stats", headers=auth).status_code == 200
    assert client.get("/api/auth/me", headers=auth).get_json() == {"username": "tester", "role": "strategic"}


def test_forged_and_malformed_tokens_are_rejected(client, token):
    assert client.get("/api/stats", headers={"Authorization": "Bearer " + token[:-3] + "abc"}).status_code == 401
    assert client.get("/api/stats", headers={"Authorization": "Bearer garbage"}).status_code == 401
    assert client.get("/api/stats", headers={"Authorization": token}).status_code == 401


def test_expired_token_is_rejected(client, token, monkeypatch):
    monkeypatch.setenv("TOKEN_TTL_HOURS", "-1")
    assert client.get("/api/stats", headers={"Authorization": f"Bearer {token}"}).status_code == 401


def test_passwords_are_stored_hashed(app):
    from database.models import User
    user = User.query.filter_by(username="tester").first()
    assert user is not None and "correct-horse-battery" not in user.password_hash


def test_cors_only_allows_configured_origins(client):
    allowed = client.get("/api/health", headers={"Origin": "http://localhost:4173"})
    assert allowed.headers.get("Access-Control-Allow-Origin") == "http://localhost:4173"
    blocked = client.get("/api/health", headers={"Origin": "https://evil.example"})
    assert blocked.headers.get("Access-Control-Allow-Origin") is None


def test_preflight_is_not_blocked_by_auth(client):
    response = client.options("/api/stats", headers={
        "Origin": "http://localhost:4173", "Access-Control-Request-Method": "GET",
        "Access-Control-Request-Headers": "authorization",
    })
    assert response.status_code == 200
