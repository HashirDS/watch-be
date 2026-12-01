"""The 17 news feeds added on 2026-11-24, the robots.txt guard, and headline sentiment.

Feed fixtures were recorded live by tests/fixtures/president/record.py --feeds.
"""
import sys
from pathlib import Path

import pytest
import requests

from database.models import WatchFetchLog, WatchItem
from services.president.connectors import robots
from services.president.connectors.feeds import NEWS_FEEDS, news_feed_connectors
from services.president.profile import active_profile, save_profile
from services.president.runner import run_connector

from tests.test_president_connectors import fixture_response, replay  # noqa: F401 (fixture)

sys.path.insert(0, str(Path(__file__).parent / "fixtures" / "president"))
from record import feed_fixture_name  # noqa: E402

# Phrases chosen to hit real headlines in the recorded feeds (tests only; the app ships none).
FEED_PROFILE = {"office_title": "feed test", "phrases": [
    {"phrase": "Fazlur Rehman", "script": "en", "is_primary": True},
    {"phrase": "Maulana Fazl", "script": "en"},
    {"phrase": "مولانا فضل الرحمان", "script": "ur"},
    {"phrase": "پرتگال", "script": "ur"},
]}


@pytest.mark.parametrize("name, url, lang, interval", NEWS_FEEDS, ids=[f[0] for f in NEWS_FEEDS])
def test_each_new_feed_runs_end_to_end_from_its_recorded_response(app, replay, name, url, lang, interval):  # noqa: F811
    save_profile(FEED_PROFILE)
    routes, _ = replay
    routes[url] = feed_fixture_name(name)
    connector = next(c for c in news_feed_connectors() if c.name == name)
    assert connector.respect_robots and connector.interval_s == interval
    summary = run_connector(connector, active_profile())
    log = WatchFetchLog.query.one()
    assert summary["status"] == "ok" and log.http_status == 200
    assert summary["fetched"] > 0
    for row in WatchItem.query.all():
        assert row.lang in {"en", "ur", "roman"}
        assert row.sentiment in {"positive", "negative", "neutral"}
        assert row.sentiment_method == "headline_polarity_v2"


def test_real_story_matches_across_english_and_urdu_feeds(app, replay):  # noqa: F811
    save_profile(FEED_PROFILE)
    routes, _ = replay
    for name, url, _lang, _ in NEWS_FEEDS:
        routes[url] = feed_fixture_name(name)
    for connector in news_feed_connectors():
        run_connector(connector, active_profile())
    rows = WatchItem.query.all()
    assert {row.lang for row in rows} >= {"en", "ur"}
    assert len({row.source_name for row in rows}) >= 3


def test_robots_disallow_skips_the_source_without_fetching(app, monkeypatch):
    calls = []

    def fake_get(url, params=None, headers=None, timeout=None):
        calls.append(url)
        response = requests.Response()
        response.status_code = 200
        response._content = b"User-agent: *\nDisallow: /feed/\n"
        response.url = url
        return response

    robots.clear()
    monkeypatch.setenv("PRESIDENT_RESPECT_ROBOTS", "true")
    monkeypatch.setattr(requests, "get", fake_get)
    save_profile(FEED_PROFILE)
    connector = next(c for c in news_feed_connectors() if c.name == "ARY News")
    summary = run_connector(connector, active_profile())
    robots.clear()
    assert summary["status"] == "skipped"
    assert "robots.txt disallows" in WatchFetchLog.query.one().error_text
    assert calls == ["https://arynews.tv/robots.txt"]  # the feed itself was never requested


def test_unreachable_robots_txt_means_no_rules(monkeypatch):
    def boom(*_a, **_k):
        raise requests.ConnectionError("down")

    robots.clear()
    monkeypatch.setattr(requests, "get", boom)
    assert robots.allowed("https://example.org/feed/")
    robots.clear()


def test_sentiment_totals_trace_to_items(client, auth, app, replay):  # noqa: F811
    save_profile(FEED_PROFILE)
    routes, _ = replay
    for name, url, _lang, _ in NEWS_FEEDS:
        routes[url] = feed_fixture_name(name)
    for connector in news_feed_connectors():
        run_connector(connector, active_profile())
    series = client.get("/api/president/timeseries?hours=168", headers=auth).get_json()
    sentiment = series["sentiment_totals"]
    assert sum(sentiment[k] for k in ("positive", "negative", "neutral")) + sentiment["unscored"] == series["totals"]["total"]
    for key in ("positive", "negative", "neutral"):
        listed = client.get(f"/api/president/items?hours=169&sentiment={key}&per_page=200", headers=auth).get_json()
        assert listed["total"] == sentiment[key], key


def test_sentiment_is_separate_from_stance(app):
    from services.president.runner import headline_sentiment

    assert headline_sentiment("لاہور میں احتجاج اور فائرنگ") == "negative"
    assert headline_sentiment("Peace agreement brings relief") == "positive"


# ---- headline sentiment v2, on real headlines stored by the live run of 2026-11-24 ----

@pytest.mark.parametrize("title, expected", [
    # Objective diplomatic copy: the shared scorer called these negative (TextBlob "foreign" -0.12).
    ("President Asif Ali Zardari in a meeting with Minister of State and Foreign Affairs of Portugal", "neutral"),
    ("President discusses expanding bilateral cooperation with Portuguese Foreign Minister", "neutral"),
    # "first" / "new" are not opinions (shared scorer: positive).
    ("who was the first president of Pakistan? #sawaljawab #quiz", "neutral"),
    ("Referendum proposal resurfaces amid debate over creation of new provinces", "neutral"),
    # Word-list hits.
    ("The most corrupt President in the world Asif Ali Zardari #corruptionexposed", "negative"),
    ("President Asif Ali Zardari calls key meeting on Middle East crisis", "negative"),
    ("لاہور میں احتجاج اور فائرنگ", "negative"),
    ("Peace agreement brings relief", "positive"),
])
def test_headline_sentiment_v2(title, expected):
    from services.president.sentiment import headline_sentiment

    assert headline_sentiment(title) == expected


def test_sentiment_words_match_whole_words_only():
    from services.president.sentiment import score

    # "aman" (peace, roman Urdu) must not fire inside "Germany"/"Romania"-style words.
    assert score("Germany and Romania hold talks")[0] == "neutral"


def test_backfill_upgrades_older_method(app):
    from database.db import db
    from datetime import datetime
    from services.president.analytics import backfill_sentiment

    save_profile(FEED_PROFILE)
    db.session.add(WatchItem(
        source_name="t", url="https://example.org/a", title_raw="Peace agreement brings relief", title_norm="x",
        lang="en", first_seen_at=datetime.utcnow(), matched_phrase_text="x", matched_field="title",
        stance="neutral", stance_confidence=0, stance_method="lexicon_v1", domain_or_account="example.org",
        sentiment="negative", sentiment_method="headline_polarity_v1",
    ))
    db.session.commit()
    assert backfill_sentiment() == 1
    row = WatchItem.query.one()
    assert (row.sentiment, row.sentiment_method) == ("positive", "headline_polarity_v2")
