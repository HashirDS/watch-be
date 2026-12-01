from datetime import datetime, timedelta

import pytest

from database.models import SocialPost, TrendPoint
from services import live_sources, sources, trend_analytics
from services.live_sources import store_points
from tests.test_parsers import TRENDS24_HTML, TWITTER_TRENDING_HTML


class FakeResponse:
    def __init__(self, text="", payload=None):
        self.text = text
        self.content = text.encode("utf-8")
        self._payload = payload

    def json(self):
        return self._payload


def _snapshots(now):
    """Two snapshots one hour apart for the X volume source."""
    store_points("x_volume", [
        {"topic": "#Steady", "volume": 20_000}, {"topic": "#Rising", "volume": 4_000},
        {"topic": "#Falling", "volume": 9_000}, {"topic": "#Gone", "volume": 1_000},
    ], captured_at=now - timedelta(hours=1))
    store_points("x_volume", [
        {"topic": "#Steady", "volume": 20_000}, {"topic": "#Rising", "volume": 12_000},
        {"topic": "#Falling", "volume": 3_000}, {"topic": "#Fresh", "volume": 15_000},
    ], captured_at=now)


def test_movers_split_rising_falling_new_dropped(app):
    now = datetime.utcnow().replace(microsecond=0)
    _snapshots(now)
    report = trend_analytics.movers("x_volume", window="1h")
    assert report["metric"] == "volume"
    assert [(r["topic"], r["change"], r["change_percent"]) for r in report["rising"]] == [("#Rising", 8_000, 200.0)]
    assert [(r["topic"], r["change"]) for r in report["falling"]] == [("#Falling", -6_000)]
    assert [r["topic"] for r in report["new"]] == ["#Fresh"]
    assert [r["topic"] for r in report["dropped"]] == ["#Gone"]


def test_movers_use_rank_when_source_has_no_volumes(app):
    now = datetime.utcnow().replace(microsecond=0)
    store_points("x_rank", [{"topic": "A", "rank": 1}, {"topic": "B", "rank": 2}], captured_at=now - timedelta(hours=1))
    store_points("x_rank", [{"topic": "B", "rank": 1}, {"topic": "A", "rank": 2}], captured_at=now)
    report = trend_analytics.movers("x_rank", window="1h")
    assert report["metric"] == "rank"
    assert [r["topic"] for r in report["rising"]] == ["B"] and [r["topic"] for r in report["falling"]] == ["A"]


def test_movers_with_no_or_single_snapshot(app):
    assert trend_analytics.movers("x_volume")["rising"] == []
    store_points("x_volume", [{"topic": "#Only", "volume": 5}])
    report = trend_analytics.movers("x_volume")
    assert report["baseline_at"] is None and report["new"] == []


def test_timeline_endpoint_returns_minute_level_points(client, auth, app):
    now = datetime.utcnow().replace(microsecond=0)
    for minutes_ago, volume in ((50, 1_000), (25, 2_000), (5, 6_000)):
        store_points("x_volume", [{"topic": "#Hot", "volume": volume}, {"topic": "#Cold", "volume": 10}],
                     captured_at=now - timedelta(minutes=minutes_ago))
    store_points("x_volume", [{"topic": "#Hot", "volume": 1}], captured_at=now - timedelta(hours=5))

    body = client.get("/api/trends/timeline?source=x_volume&window=1h&limit=1", headers=auth).get_json()
    assert body["window"] == "1h" and [s["topic"] for s in body["series"]] == ["#Hot"]
    assert [p["volume"] for p in body["series"][0]["points"]] == [1_000, 2_000, 6_000]

    quarter = client.get("/api/trends/timeline?window=15m&topics=%23Hot", headers=auth).get_json()
    assert [p["volume"] for p in quarter["series"][0]["points"]] == [6_000]
    wide = client.get("/api/trends/timeline?window=6h&topics=%23Hot,%23Cold", headers=auth).get_json()
    assert len(wide["series"]) == 2 and len(wide["series"][0]["points"]) == 4
    assert client.get("/api/trends/timeline?window=bogus", headers=auth).get_json()["window"] == "1h"


def test_movers_and_sources_endpoints(client, auth, app):
    now = datetime.utcnow().replace(microsecond=0)
    _snapshots(now)
    store_points("google_trends", [{"topic": "hardik pandya", "volume": 200}], captured_at=now)
    movers = client.get("/api/trends/movers?window=1h", headers=auth).get_json()
    assert movers["rising"][0]["topic"] == "#Rising"
    multi = client.get("/api/trends/sources?limit=2", headers=auth).get_json()
    assert set(multi["sources"]) == {"google_trends", "x_volume"}
    assert len(multi["sources"]["x_volume"]["items"]) == 2
    assert multi["labels"]["google_trends"] == "Google Trends Pakistan"


def test_detect_spikes_on_size_growth_and_new_arrivals(app, monkeypatch):
    monkeypatch.setenv("SPIKE_MIN_VOLUME", "18000")
    monkeypatch.setenv("SPIKE_GROWTH_PERCENT", "100")
    monkeypatch.setenv("TREND_FAST_VOLUME", "10000")
    now = datetime.utcnow().replace(microsecond=0)
    _snapshots(now)
    spikes = {s["topic"]: s for s in trend_analytics.detect_spikes()}
    assert set(spikes) == {"#Steady", "#Rising", "#Fresh"}
    assert spikes["#Steady"]["level"] == "HIGH" and "20,000" in spikes["#Steady"]["reason"]
    assert spikes["#Rising"]["level"] == "HIGH" and "Up 200%" in spikes["#Rising"]["reason"]
    assert spikes["#Fresh"]["level"] == "MEDIUM"


def test_spike_alert_list_dedupes_and_caps(app):
    from app import build_spike_alerts
    spikes = [{"topic": "#A", "level": "HIGH", "volume": 60_000, "reason": "Volume now 60,000."}]
    alerts, total, high, sent = build_spike_alerts([], 0, 0, spikes)
    assert len(alerts) == 1 and total == 1 and high == 1 and len(sent) == 1
    alerts, total, high, sent = build_spike_alerts(alerts, total, high, spikes)
    assert len(alerts) == 1 and total == 1 and high == 1 and sent == []      # same alert: no re-broadcast
    changed = [{"topic": "#A", "level": "HIGH", "volume": 90_000, "reason": "Volume now 90,000."}]
    alerts, total, high, sent = build_spike_alerts(alerts, total, high, changed)
    assert total == 1 and len(sent) == 1 and alerts[0]["volume"] == 90_000
    many = [{"topic": f"#T{i}", "level": "MEDIUM", "volume": 1, "reason": "r"} for i in range(20)]
    alerts, total, high, sent = build_spike_alerts(alerts, total, high, many)
    assert len(alerts) == 15 and total == 21 and high == 1


def test_x_volume_sync_stores_scaled_volumes(app, monkeypatch):
    import scrapers.trendscrapping as scraper
    from services.metadata import sync_metadata
    monkeypatch.setattr(scraper, "http_get", lambda *a, **k: FakeResponse(TWITTER_TRENDING_HTML))
    scraper.sync_trends24_data(app)
    assert sync_metadata["live_hashtags"][0] == "#Big"
    assert sync_metadata["live_hashtag_volumes"]["#SymbolOfPrideCDF"] == 14_000
    assert TrendPoint.query.filter_by(source="x_volume").count() == 4
    assert sources.snapshot()["x_volume"]["status"] == "ok"


def test_x_volume_sync_records_outage_and_keeps_previous_tags(app, monkeypatch):
    import scrapers.trendscrapping as scraper
    from services.metadata import sync_metadata
    sync_metadata["live_hashtags"] = ["#Earlier"]

    def _boom(*args, **kwargs):
        raise ConnectionError("site down")

    monkeypatch.setattr(scraper, "http_get", _boom)
    scraper.sync_trends24_data(app)
    assert sync_metadata["live_hashtags"] == ["#Earlier"]
    assert sources.snapshot()["x_volume"]["status"] == "error"


def test_trendrank_scrape_without_browser(app, monkeypatch):
    import scrapers.twitter_updated_scrap as scraper
    from database.models import TrendRank
    monkeypatch.setattr(scraper, "http_get", lambda *a, **k: FakeResponse(TRENDS24_HTML))
    history = scraper.scrape_and_store_trends()
    assert history["Saqib Khan"] == {0: 2, 1: 2}
    assert TrendRank.query.count() == 5
    assert TrendPoint.query.filter_by(source="x_rank").count() == 3


def test_collectors_survive_one_failing_source(app, monkeypatch):
    def fake_get(url, **kwargs):
        if "bsky" in url:
            return FakeResponse(payload={"trends": [{"displayName": "Topic", "postCount": 9}]})
        if "mastodon" in url:
            return FakeResponse(payload=[{"name": "tag", "history": [{"uses": "3"}]}])
        if "gdeltproject" in url:
            return FakeResponse(payload={"articles": [
                {"url": "https://dawn.com/1", "title": "Flood warning for Karachi", "seendate": "20261112T063000Z",
                 "domain": "dawn.com"},
                {"url": "https://dawn.com/2", "title": "Flood warning for Karachi", "seendate": "20261112T063100Z",
                 "domain": "dawn.com"},
            ]})
        raise ConnectionError("blocked")

    monkeypatch.setattr(live_sources, "http_get", fake_get)
    from services import gdelt as gdelt_client
    monkeypatch.setattr(
        gdelt_client,
        "gdelt_get",
        lambda params=None, timeout=25: fake_get("https://api.gdeltproject.org/api/v2/doc/doc"),
    )
    results = live_sources.run_collectors_once()
    assert results["bluesky"] == 1 and results["mastodon"] == 1 and results["gdelt_news"] == 1
    assert str(results["google_trends"]).startswith("error") and str(results["reddit"]).startswith("error")
    post = SocialPost.query.one()
    assert post.city == "Karachi" and post.created_at == datetime(2026, 11, 12, 6, 30)
    health = sources.snapshot()
    assert health["bluesky"]["status"] == "ok" and health["google_trends"]["status"] == "error"
    assert live_sources.run_collectors_once()["gdelt_news"] == 0        # duplicates are not re-added


def test_old_points_are_pruned(app):
    store_points("x_volume", [{"topic": "#Old", "volume": 1}], captured_at=datetime.utcnow() - timedelta(days=9))
    store_points("x_volume", [{"topic": "#New", "volume": 1}])
    assert live_sources.prune_old_points() == 1
    assert [p.topic for p in TrendPoint.query.all()] == ["#New"]


def test_health_sources_endpoint_lists_failures(client, auth, app):
    sources.record_ok("google_trends", 10)
    sources.record_error("reddit", "403 Forbidden")
    sources.record_ok("mastodon", 0)
    body = client.get("/api/health/sources", headers=auth).get_json()
    assert body["failing"] == ["reddit"] and body["healthy"] == 2
    assert body["sources"]["mastodon"]["status"] == "empty"
    assert body["sources"]["reddit"]["last_error"] == "403 Forbidden"


def test_news_latest_respects_minutes(client, auth, app):
    from database.db import db
    now = datetime.utcnow()
    db.session.add(SocialPost(source="Dawn News", text="ten minutes ago", created_at=now - timedelta(minutes=10)))
    db.session.add(SocialPost(source="Dawn News", text="three hours ago", created_at=now - timedelta(hours=3)))
    db.session.commit()
    recent = client.get("/api/news/latest?minutes=30", headers=auth).get_json()
    assert [i["text"] for i in recent["items"]] == ["ten minutes ago"]
    assert client.get("/api/news/latest?minutes=600", headers=auth).get_json()["count"] == 2


def test_news_rss_feeds_use_xml_endpoints_not_html_homepages():
    from services.collector import NEWS_RSS_FEEDS
    by_name = {item["name"]: item["url"] for item in NEWS_RSS_FEEDS}
    assert by_name["The Express Tribune"].endswith("/feed/home")
    assert by_name["The Nation"].endswith("/rss/latest")
    assert by_name["The News International"].endswith("/rss/1/1")
    assert "/rss" != by_name["The Express Tribune"].rstrip("/").split(".pk")[-1]


def test_gdelt_backs_off_fifteen_minutes_on_429(monkeypatch):
    from services import gdelt as gdelt_client

    class _Resp:
        status_code = 429
        def raise_for_status(self):
            raise sources.requests.HTTPError("429", response=self)

    monkeypatch.setattr(gdelt_client.requests, "get", lambda *a, **k: _Resp())
    monkeypatch.setattr(gdelt_client.time, "sleep", lambda *_: None)
    with pytest.raises(sources.requests.HTTPError):
        gdelt_client.gdelt_get({"query": "x"})
    with pytest.raises(sources.requests.HTTPError, match="backing off"):
        gdelt_client.gdelt_get({"query": "x"})


def test_gdelt_article_collector_skips_when_fresh(app, monkeypatch):
    from services import gdelt as gdelt_client
    gdelt_client.mark_articles_fetched()
    called = {"n": 0}
    monkeypatch.setattr(gdelt_client, "gdelt_get", lambda *a, **k: called.__setitem__("n", called["n"] + 1))
    assert live_sources.collect_gdelt_news() == 0
    assert called["n"] == 0


def test_world_endpoints_cache_and_report_outages(client, auth, app, monkeypatch):
    calls = {"n": 0}

    def fake_get(url, **kwargs):
        calls["n"] += 1
        return FakeResponse(payload={"features": [
            {"id": "us1", "properties": {"mag": 5.1, "place": "Hindu Kush", "time": 1794466564000},
             "geometry": {"coordinates": [70.5, 36.4, 10]}},
        ]})

    monkeypatch.setattr(live_sources, "http_get", fake_get)
    first = client.get("/api/world/earthquakes", headers=auth).get_json()
    client.get("/api/world/earthquakes", headers=auth)
    assert first["count"] == 1 and first["events"][0]["magnitude"] == 5.1
    assert calls["n"] == 1                                            # second call served from cache

    def _boom(url, **kwargs):
        raise ConnectionError("offline")

    monkeypatch.setattr(live_sources, "http_get", _boom)
    down = client.get("/api/world/events", headers=auth)
    assert down.status_code == 502 and down.get_json()["events"] == []


def test_world_disasters_parses_gdacs_geojson(client, auth, app, monkeypatch):
    from tests.test_parsers import GDACS_GEOJSON_SAMPLE

    monkeypatch.setattr(live_sources, "http_get", lambda url, **kwargs: FakeResponse(payload=GDACS_GEOJSON_SAMPLE))
    live_sources.clear_cache()
    body = client.get("/api/world/disasters", headers=auth).get_json()
    assert body["count"] == 1
    assert body["events"][0]["title"] == "Green flood alert in Pakistan"
    assert body["events"][0]["alert"] == "Green"


def test_socket_requires_a_valid_token(app, token):
    from app import socketio
    anonymous = socketio.test_client(app)
    assert not anonymous.is_connected()
    signed_in = socketio.test_client(app, auth={"token": token})
    assert signed_in.is_connected()
    socketio.emit("new_spike", {"title": "Trend Spike: #A"})
    received = signed_in.get_received()
    assert received and received[0]["name"] == "new_spike"
    signed_in.disconnect()


def test_client_emitted_new_spike_reaches_no_other_client(app, token):
    from app import socketio

    sender = socketio.test_client(app, auth={"token": token})
    receiver = socketio.test_client(app, auth={"token": token})
    sender.get_received()
    receiver.get_received()
    sender.emit("new_spike", {"title": "injected by client", "subtext": "should not appear"})
    assert not any(event["name"] == "new_spike" for event in receiver.get_received())
    assert not any(event["name"] == "new_spike" for event in sender.get_received())
    sender.disconnect()
    receiver.disconnect()


def test_admin_test_spike_404_when_flag_off(client, auth, monkeypatch):
    monkeypatch.setenv("ALLOW_TEST_EVENTS", "false")
    response = client.post("/api/admin/test-spike", headers=auth)
    assert response.status_code == 404


def test_admin_test_spike_403_for_non_strategic(client, app, monkeypatch):
    from database.db import db
    from database.models import User
    from werkzeug.security import generate_password_hash

    monkeypatch.setenv("ALLOW_TEST_EVENTS", "true")
    db.session.add(User(
        username="field-op",
        password_hash=generate_password_hash("field-pass"),
        role="field",
    ))
    db.session.commit()
    login = client.post("/api/auth/login", json={"username": "field-op", "password": "field-pass"})
    assert login.status_code == 200
    token = login.get_json()["token"]
    response = client.post("/api/admin/test-spike", headers={"Authorization": f"Bearer {token}"})
    assert response.status_code == 403


def test_gdelt_backoff_doubles_on_repeated_429_and_resets_on_success(monkeypatch):
    import requests as _requests
    from services import gdelt as g

    g.reset_gdelt_throttle()
    clock = {"t": 1_000_000.0}
    monkeypatch.setattr(g.time, "time", lambda: clock["t"])
    monkeypatch.setattr(g.time, "sleep", lambda s: clock.__setitem__("t", clock["t"] + s))
    statuses = iter([429, 429, 200])

    def fake_get(*_a, **_k):
        response = _requests.Response()
        response.status_code = next(statuses)
        response._content = b'{"articles": []}'
        return response

    monkeypatch.setattr(g.requests, "get", fake_get)
    waits = []
    for _ in range(2):
        with pytest.raises(_requests.HTTPError):
            g.gdelt_get({"query": "x"})
        waits.append(g._backoff_until - clock["t"])
        clock["t"] = g._backoff_until + 1
    assert waits == [15 * 60, 30 * 60]
    g.gdelt_get({"query": "x"})
    assert g._backoff_level == 0 and g.current_backoff_seconds() == 15 * 60
    assert g.current_backoff_seconds(10) == 2 * 60 * 60  # capped
    g.reset_gdelt_throttle()
