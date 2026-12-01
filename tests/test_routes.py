from datetime import datetime, timedelta

from database.db import db
from database.models import SentimentSnapshot, SocialPost, TrendingTrend, TrendRank, YouTubeNews
from services.collector import link_city_from_text
from services.metadata import sync_metadata


def _post(text, sentiment="neutral", city=None, hashtag="", source="Dawn News", created_at=None):
    db.session.add(SocialPost(source=source, text=text, sentiment=sentiment, city=city,
                              hashtag=hashtag, topic="General News",
                              created_at=created_at or datetime.utcnow()))


def test_empty_database_returns_zeros_not_invented_numbers(client, auth):
    overview = client.get("/api/overview", headers=auth).get_json()
    assert (overview["positive"], overview["neutral"], overview["negative"], overview["total_mentions"]) == (0, 0, 0, 0)
    assert overview["has_data"] is False
    assert client.get("/api/city-activity", headers=auth).get_json() == []
    stats = client.get("/api/stats", headers=auth).get_json()
    assert stats["totalMentions"] == 0 and stats["mentionTrend"] == "0%" and stats["positiveSentimentPercent"] == 0
    crisis = client.get("/api/crisis-feed", headers=auth).get_json()
    assert crisis["rumors"] == [] and crisis["stats"]["rumors_count"] == 0


def test_stats_are_computed_from_real_rows(client, auth, app):
    now = datetime.utcnow()
    today = datetime(now.year, now.month, now.day) + timedelta(minutes=1)
    yesterday = today - timedelta(days=1)
    for i in range(3):
        _post(f"today {i}", sentiment="positive", created_at=today)
    _post("yesterday a", sentiment="negative", created_at=yesterday)
    _post("yesterday b", sentiment="positive", created_at=yesterday)
    db.session.add(TrendingTrend(topic="#A", count=60_000, speed="VOLATILE"))
    db.session.add(TrendingTrend(topic="#B", count=10, speed="STABLE"))
    db.session.commit()

    stats = client.get("/api/stats", headers=auth).get_json()
    assert stats["totalMentions"] == 5 and stats["todayMentions"] == 3 and stats["yesterdayMentions"] == 2
    assert stats["mentionTrend"] == "+50%"
    assert stats["positiveSentimentPercent"] == 80
    assert stats["sentimentTrend"] == "+50.0 pts"
    assert stats["activeTrends"] == 2 and stats["fastTrends"] == 1


def test_city_detection_never_guesses(app):
    assert link_city_from_text("Water supply disrupted in Karachi") == "Karachi"
    assert link_city_from_text("Protest outside Adiala jail") == "Rawalpindi"
    assert link_city_from_text("Sindh cabinet approves subsidy") == "Karachi"
    assert link_city_from_text("Capital markets rally on rate cut") is None
    assert link_city_from_text("Cricket board announces squad") is None
    assert link_city_from_text("") is None


def test_city_activity_counts_only_located_posts(client, auth, app):
    _post("a", city="Lahore"); _post("b", city="Lahore"); _post("c", city="Gwadar"); _post("d", city=None)
    db.session.commit()
    rows = client.get("/api/city-activity", headers=auth).get_json()
    assert [(r["name"], r["value"]) for r in rows] == [("Lahore: 2", 2), ("Gwadar: 1", 1)]
    assert rows[0]["mentions"] == "Punjab"


def test_hashtag_volumes_keep_urdu_tags(client, auth, app):
    _post("x", hashtag="PSL,کراچی"); _post("y", hashtag="#PSL")
    db.session.commit()
    rows = client.get("/api/hashtag-volumes", headers=auth).get_json()
    assert {"hashtag": "#PSL", "count": 2} in rows
    assert {"hashtag": "#کراچی", "count": 1} in rows


def test_live_hashtags_serve_scraped_tags_with_volumes(client, auth, app):
    from scrapers.trendscrapping import apply_live_entries
    apply_live_entries([
        {"hashtag": "#سلام_پاک_فوج", "volume": 14_000, "label": "14K"},
        {"hashtag": "#NationWithCDF", "volume": 0, "label": "N/A"},
    ])
    body = client.get("/api/live-hashtags", headers=auth).get_json()
    assert body["hashtags"] == ["#سلام_پاک_فوج", "#NationWithCDF"]
    assert body["volumes"] == {"#سلام_پاک_فوج": 14_000}


def test_live_hashtags_fall_back_to_recent_posts(client, auth, app):
    _post("x", hashtag="Budget2026"); _post("y", hashtag="Budget2026,PSL")
    db.session.commit()
    body = client.get("/api/live-hashtags", headers=auth).get_json()
    assert body["hashtags"][0] == "#Budget2026" and "#PSL" in body["hashtags"]


def test_trendrank_history_uses_hourly_buckets(client, auth, app):
    from scrapers.twitter_updated_scrap import save_trend_cards
    base = datetime(2026, 11, 12, 6, 56)
    cards = [
        {"captured_at": base, "trends": [{"name": "#A", "rank": 1, "volume": 0}, {"name": "#B", "rank": 2, "volume": 0}]},
        {"captured_at": base - timedelta(hours=1), "trends": [{"name": "#B", "rank": 1, "volume": 0}, {"name": "#A", "rank": 2, "volume": 0}]},
    ]
    assert save_trend_cards(cards) == 4
    assert save_trend_cards(cards) == 4          # re-running must not duplicate rows
    assert TrendRank.query.count() == 4
    body = client.get("/api/trendrank-history", headers=auth).get_json()
    assert len(body["hours"]) == 8 and body["hours"][-1] == "06:00"
    first = body["hashtags"][0]
    assert first["hashtag"] == "#A" and first["actual_rank"] == 1
    assert [p["rank"] for p in first["actual_series"][-2:]] == [2, 1]


def test_live_monitoring_filters_by_window(client, auth, app):
    now = datetime.utcnow()
    db.session.add(YouTubeNews(
        window_index=1, title="fresh", url="https://x/1", source="ARY News",
        captured_at=now - timedelta(minutes=20),
    ))
    db.session.add(YouTubeNews(
        window_index=1, title="older", url="https://x/2", source="GNews Article",
        captured_at=now - timedelta(hours=3),
    ))
    db.session.commit()
    one = client.get("/api/live-monitoring?time_filter=1h", headers=auth).get_json()
    four = client.get("/api/live-monitoring?time_filter=4h", headers=auth).get_json()
    assert [p["title"] for p in one["posts"]] == ["fresh"]
    assert {p["title"] for p in four["posts"]} == {"fresh", "older"}
    assert client.get("/api/live-monitoring?time_filter=abc", headers=auth).get_json()["window_hours"] == 1


def test_crisis_feed_flags_digital_surge_with_realistic_volumes(client, auth, app, monkeypatch):
    import api.crisis as crisis
    monkeypatch.setattr(crisis, "get_live_pakistan_news", lambda: [
        {"title": "Blast reported in Quetta", "severity": "critical", "source": "wire", "time": "10:00"},
    ])
    _post("good", sentiment="positive"); _post("meh", sentiment="neutral")
    db.session.add(TrendingTrend(topic="#Surge", count=120_000, speed="VOLATILE"))
    db.session.add(TrendingTrend(topic="#Small", count=900, speed="STABLE"))
    db.session.add(SentimentSnapshot(positive=1, neutral=1, negative=0))
    db.session.commit()
    body = client.get("/api/crisis-feed", headers=auth).get_json()
    surges = [i for i in body["incidents"] if i["type"] == "Digital Surge"]
    assert len(surges) == 1 and "#Surge" in surges[0]["desc"] and surges[0]["severity"] == "critical"
    assert body["stats"]["stability"] == "75%" and body["stats"]["active_threats"] == 2


def test_mobilization_detects_urdu_and_english_calls(client, auth, app):
    _post("Sab log dharna ke liye D-Chowk pohancho")
    _post("سب لوگ احتجاج میں پہنچو")
    _post("Stock market closes higher")
    db.session.add(TrendingTrend(topic="#ProtestNow", count=30_000, speed="FAST"))
    db.session.commit()
    body = client.get("/api/mobilization-signals", headers=auth).get_json()
    assert len(body["signals"]) == 2
    assert body["meetingPoints"][0]["location"] == "#ProtestNow"


def test_report_filters(client, auth, app):
    _post("pos fb", sentiment="positive", source="Facebook", created_at=datetime(2026, 11, 10, 12))
    _post("neg dawn", sentiment="negative", source="Dawn News", created_at=datetime(2026, 11, 11, 12))
    db.session.commit()
    everything = client.post("/api/reports/generate-report", json={"sentiment": "all"}, headers=auth).get_json()
    assert everything["count"] == 2 and everything["summary"]["positive"] == 1
    negative = client.post("/api/reports/generate-report", json={"sentiment": "negative"}, headers=auth).get_json()
    assert [r["content"] for r in negative["data"]] == ["neg dawn"]
    ranged = client.post("/api/reports/generate-report",
                         json={"startDate": "2026-11-10", "endDate": "2026-11-10", "source": "Facebook"},
                         headers=auth).get_json()
    assert [r["content"] for r in ranged["data"]] == ["pos fb"]
    assert client.post("/api/reports/generate-report", data="oops", headers=auth).status_code == 400


def test_analyze_situation_validates_input_and_configuration(client, auth):
    assert client.post("/api/analyze-situation", headers=auth).status_code == 400
    missing_key = client.post("/api/analyze-situation", data={"text": "protest in lahore"}, headers=auth)
    assert missing_key.status_code == 503 and "GROQ_API_KEY" in missing_key.get_json()["error"]
    too_long = client.post("/api/analyze-situation", data={"text": "x" * 12_001}, headers=auth)
    assert too_long.status_code == 413


def test_analyze_situation_returns_model_json(client, auth, monkeypatch):
    import api.analysis as analysis

    class _Completions:
        @staticmethod
        def create(**kwargs):
            message = type("M", (), {"content": '{"situation": "Test", "severity": "low", "escalationScore": 5}'})
            return type("C", (), {"choices": [type("Ch", (), {"message": message})]})

    fake = type("Groq", (), {"chat": type("Chat", (), {"completions": _Completions})})
    monkeypatch.setattr(analysis, "_groq_client", lambda: fake)
    body = client.post("/api/analyze-situation", data={"text": "protest in lahore"}, headers=auth).get_json()
    assert body == {"situation": "Test", "severity": "low", "escalationScore": 5}


def test_unknown_route_is_404_after_login(client, auth):
    assert client.get("/api/trending", headers=auth).status_code == 404


def test_recent_spikes_shape(client, auth, app):
    sync_metadata["spike_alerts"] = [{"title": "Trend Spike: #A", "level": "HIGH"}]
    sync_metadata["spike_alert_total"] = 3
    body = client.get("/api/recent-spikes", headers=auth).get_json()
    assert body["count"] == 1 and body["total"] == 3 and body["status"] == "success"
