"""Bluesky search, engagement counts (Mastodon, Bluesky, YouTube) and the /social endpoint.
Fixtures recorded live 2026-11-24 by record.py --social."""
import json
from datetime import datetime, timedelta

import pytest

from database.db import db
from database.models import TrendPoint, WatchItem
from services.president.connectors.keyed import YouTubeSearch
from services.president.connectors.social import BlueskySearch, MastodonTags, parse_bluesky
from services.president.profile import active_profile, save_profile
from services.president.runner import run_connector

from tests.test_president_connectors import FIX, TEST_PROFILE, replay  # noqa: F401 (fixture)


@pytest.fixture()
def profile(app):
    save_profile(TEST_PROFILE)
    return active_profile()


def test_bluesky_parse_real_response():
    items = parse_bluesky(json.loads((FIX / "bluesky_search.json").read_text(encoding="utf-8")), "Bluesky search")
    assert len(items) == 50
    assert all(i.url.startswith("https://bsky.app/profile/") and "/post/" in i.url for i in items)
    assert all(i.metrics and set(i.metrics) == {"likes", "shares", "replies"} for i in items)
    ppp = next(i for i in items if i.domain_or_account == "pppofficial.bsky.social")
    assert ppp.metrics == {"likes": 3, "shares": 2, "replies": 0}


def test_bluesky_connector_stores_items_with_engagement(app, profile, replay, monkeypatch):  # noqa: F811
    routes, calls = replay
    routes["https://api.bsky.app/"] = "bluesky_search.json"
    summary = run_connector(BlueskySearch(gap_s=0), profile)
    assert summary["status"] == "ok" and summary["fetched"] == 50 and summary["stored"] > 0
    assert calls[0][1]["q"].startswith('"') and calls[0][1]["sort"] == "latest"
    rows = WatchItem.query.filter_by(source_name="Bluesky search").all()
    assert all(r.likes is not None and r.metrics_at is not None for r in rows)


def test_bluesky_queries_rotate_and_cap_at_three(profile):
    connector = BlueskySearch(gap_s=0)
    assert len(connector.queries(profile)) == 3  # the three primary phrases of TEST_PROFILE


def test_mastodon_engagement_is_stored(app, profile, replay):  # noqa: F811
    routes, _ = replay
    routes["https://mastodon.social/"] = "mastodon_tag_pakistan.json"
    run_connector(MastodonTags(tag_gap_s=0), profile)
    for row in WatchItem.query.all():
        assert row.likes is not None and row.shares is not None and row.replies is not None


def test_youtube_statistics_fill_views_likes_comments(app, replay, monkeypatch):  # noqa: F811
    monkeypatch.setenv("YOUTUBE_API_KEY", "test-key-not-real")
    save_profile({"office_title": "yt", "phrases": [{"phrase": "President", "script": "en", "is_primary": True}]})
    routes, calls = replay
    routes["https://www.googleapis.com/youtube/v3/search"] = "youtube_search.json"
    routes["https://www.googleapis.com/youtube/v3/videos"] = "youtube_stats.json"
    summary = run_connector(YouTubeSearch(), active_profile())
    rows = WatchItem.query.all()
    assert summary["stored"] == len(rows) > 0
    assert any(r.views and r.views > 0 for r in rows)
    assert calls[1][1]["part"] == "statistics"


def test_youtube_statistics_failure_keeps_items(app, replay, monkeypatch):  # noqa: F811
    monkeypatch.setenv("YOUTUBE_API_KEY", "test-key-not-real")
    save_profile({"office_title": "yt", "phrases": [{"phrase": "President", "script": "en", "is_primary": True}]})
    routes, _ = replay
    routes["https://www.googleapis.com/youtube/v3/search"] = "youtube_search.json"  # /videos not routed: fails
    summary = run_connector(YouTubeSearch(), active_profile())
    assert summary["status"] == "ok" and summary["stored"] > 0
    assert "statistics unavailable" in (summary["error"] or "")
    assert all(r.views is None for r in WatchItem.query.all())


def test_engagement_refreshes_on_later_runs(app, profile, replay):  # noqa: F811
    routes, _ = replay
    routes["https://api.bsky.app/"] = "bluesky_search.json"
    run_connector(BlueskySearch(gap_s=0), profile)
    row = WatchItem.query.filter(WatchItem.source_name == "Bluesky search").first()
    row.likes = 0
    db.session.commit()
    original = row.url
    run_connector(BlueskySearch(gap_s=0), profile)
    refreshed = WatchItem.query.filter_by(url=original).one()
    data = json.loads((FIX / "bluesky_search.json").read_text(encoding="utf-8"))
    expected = next(p["likeCount"] for p in data["posts"] if p["uri"].endswith(original.rsplit("/", 1)[-1]))
    assert refreshed.likes == expected


def test_social_endpoint_totals_trace_to_items(client, auth, app, profile, replay):  # noqa: F811
    routes, _ = replay
    routes["https://api.bsky.app/"] = "bluesky_search.json"
    run_connector(BlueskySearch(gap_s=0), profile)
    body = client.get("/api/president/social?hours=720", headers=auth).get_json()
    bsky = next(p for p in body["platforms"] if p["source"] == "Bluesky search")
    listed = client.get("/api/president/items?hours=720&source=Bluesky%20search&per_page=200", headers=auth).get_json()
    assert bsky["items"] == listed["total"]
    assert bsky["likes"] == sum(i["likes"] or 0 for i in listed["items"])
    scores = [i["interactions"] or 0 for i in body["top_engaged"]]
    assert scores == sorted(scores, reverse=True)


def test_x_trends_flag_office_hashtags(client, auth, app, profile):
    now = datetime.utcnow()
    db.session.add_all([
        TrendPoint(source="x_volume", topic="#PresidentZardari", volume=12000, rank=3, captured_at=now),
        TrendPoint(source="x_volume", topic="#NewYear2026", volume=50000, rank=1, captured_at=now),
        TrendPoint(source="x_volume", topic="#PresidentZardari", volume=9000, rank=5, captured_at=now - timedelta(hours=2)),
    ])
    db.session.commit()
    x = client.get("/api/president/social", headers=auth).get_json()["x"]
    flags = {t["topic"]: t["mentions_office"] for t in x["trends"]}
    assert flags == {"#NewYear2026": False, "#PresidentZardari": True}
    assert x["office_trends_24h"][0]["topic"] == "#PresidentZardari" and x["office_trends_24h"][0]["latest_volume"] == 12000
    TrendPoint.query.delete()
    db.session.commit()
