"""Connector parsing and integration, replayed from responses recorded live.

Fixtures in tests/fixtures/president/ were saved byte-for-byte by record.py on 2026-11-24.
The test profile below exists only inside these tests; the app ships with no profile.
"""
import json
from datetime import date, datetime
from pathlib import Path

import pytest
import requests
from requests.structures import CaseInsensitiveDict

from database.models import SocialPost, WatchFetchLog, WatchItem
from services.president.connectors.feeds import (
    AppFeed, AppSearch, DawnHome, ExpressUrdu, parse_rfc822, parse_rss,
)
from services.president.connectors.gdelt import GdeltDoc, build_queries, classify_gdelt
from services.president.connectors.keyed import GNewsSearch, YouTubeSearch, gnews_query
from services.president.connectors.radio import RadioPakistanEn, RadioPakistanUr, parse_radio_list, url_date
from services.president.connectors.social import MastodonTags
from services.president.profile import active_profile, save_profile
from services.president.runner import run_connector

FIX = Path(__file__).parent / "fixtures" / "president"

TEST_PROFILE = {
    "office_title": "test profile (tests only)",
    "phrases": [
        {"phrase": "President Zardari", "script": "en", "is_primary": True, "use_as_tag": True},
        {"phrase": "President Asif Ali Zardari", "script": "en", "is_primary": True},
        {"phrase": "صدر مملکت", "script": "ur", "is_primary": True},
        {"phrase": "صدر اور وزیراعظم", "script": "ur"},
    ],
}


def fixture_response(name):
    meta = json.loads((FIX / (name + ".meta.json")).read_text(encoding="utf-8"))
    response = requests.Response()
    response.status_code = meta["status"]
    response._content = (FIX / name).read_bytes()
    response.headers = CaseInsensitiveDict({"Content-Type": meta.get("content_type") or ""})
    response.url = meta["url"]
    return response


@pytest.fixture()
def replay(monkeypatch):
    """Route requests.get to recorded fixtures by URL; record every call made."""
    routes = {}
    calls = []

    def fake_get(url, params=None, headers=None, timeout=None):
        calls.append((url, dict(params or {})))
        for prefix, name in routes.items():
            if url.startswith(prefix):
                return fixture_response(name)
        raise AssertionError(f"unexpected live request to {url}")

    monkeypatch.setattr(requests, "get", fake_get)
    return routes, calls


@pytest.fixture()
def profile(app):
    save_profile(TEST_PROFILE)
    return active_profile()


# ---------------------------------------------------------------- date parsing

def test_express_two_digit_year_is_parsed_with_email_utils():
    raw = (FIX / "express_feed.xml").read_text(encoding="utf-8")
    assert "<pubDate>Tue, 24 Nov 26 07:30:53 +0500</pubDate>" in raw  # as served
    assert parse_rfc822("Tue, 24 Nov 26 07:30:53 +0500") == datetime(2026, 11, 24, 2, 30, 53)
    assert parse_rfc822("Thu, 19 Nov 26 06:25:23 +0000") == datetime(2026, 11, 19, 6, 25, 23)
    with pytest.raises(ValueError):  # why a fixed %Y strptime is not used
        datetime.strptime("Tue, 24 Nov 26 07:30:53 +0500", "%a, %d %b %Y %H:%M:%S %z")


def test_express_feed_items_all_parse_to_2026():
    items, channel = parse_rss((FIX / "express_feed.xml").read_bytes(), "express.pk", "ur")
    assert channel == "The Express News"
    assert len(items) == 50
    assert {item.published_at.year for item in items} == {2026}
    assert all(item.body for item in items)  # content:encoded, HTML stripped


def test_radio_url_date_parsing():
    assert url_date("https://www.radio.gov.pk/24-11-2026/some-slug") == date(2026, 11, 24)
    assert url_date("/01-02-2026/x") == date(2026, 2, 1)
    assert url_date("https://www.radio.gov.pk/32-13-2026/bad-date") is None
    assert url_date("https://www.radio.gov.pk/newslist/1") is None


def test_radio_en_titles_come_from_the_card_not_the_link_text():
    items = parse_radio_list((FIX / "radio_en_newslist_1.html").read_bytes(),
                             "https://www.radio.gov.pk/newslist/1", "Radio Pakistan EN", "en")
    assert len(items) == 12
    assert all(item.title.lower() != "read detail" for item in items)
    first = items[0]
    assert first.url == "https://www.radio.gov.pk/24-11-2026/pm-reaffirms-support-for-kashmiris-right-to-self-determination"
    assert first.title == "Federal govt to continue support for AJK's development: PM"
    assert first.published_at is None  # no synthetic time; first_seen_at places it


def test_radio_ur_parses_urdu_titles_and_dedupes_repeated_links():
    items = parse_radio_list((FIX / "radio_ur_newslist_70.html").read_bytes(),
                             "https://urdu.radio.gov.pk/newslist/70", "Radio Pakistan UR", "ur")
    assert len(items) == 15  # 16 dated links, one story listed twice
    assert len({item.url for item in items}) == 15
    assert any(item.title.startswith("صدر اور وزیراعظم") for item in items)


def test_radio_pages_rotate_and_never_exceed_three():
    radio = RadioPakistanUr(page_gap_s=0)
    runs = [radio.next_pages() for _ in range(3)]
    assert all(len(pages) <= 3 and pages[0] == "/" for pages in runs)
    assert {p for pages in runs for p in pages[1:]} == set(RadioPakistanUr.pages[1:])


# ---------------------------------------------------------------- GDELT

def test_gdelt_throttle_notice_recorded_live_is_throttled():
    response = fixture_response("gdelt_throttle_probe.txt")
    assert response.status_code == 429
    status, articles, note = classify_gdelt(response.status_code, response.text)
    assert status == "throttled" and articles is None
    assert "limit requests" in note.lower()


def test_gdelt_plain_text_notice_with_200_is_still_throttled():
    body = fixture_response("gdelt_throttle_probe.txt").text  # same live text, served as 200
    assert classify_gdelt(200, body)[0] == "throttled"


@pytest.mark.parametrize("body", ["", "   ", "{}"])
def test_gdelt_empty_or_bare_object_is_throttled_not_empty(body):
    assert classify_gdelt(200, body)[0] == "throttled"


def test_gdelt_real_artlist_is_ok_and_empty_list_is_empty():
    status, articles, _ = classify_gdelt(200, fixture_response("gdelt_artlist.json").text)
    assert status == "ok" and len(articles) == 24
    assert classify_gdelt(200, '{"articles": []}')[0] == "empty"
    assert classify_gdelt(200, "The specified phrase is too short.")[0] == "error"


def test_gdelt_queries_quote_and_or_phrases():
    assert build_queries(["President Zardari"]) == ['"President Zardari"']
    assert build_queries(["a b", "c d"]) == ['("a b" OR "c d")']
    assert len(build_queries([f"p{i} x" for i in range(7)])) == 2


def test_gnews_query_stays_under_200_chars_with_whole_phrases():
    query = gnews_query([f"phrase number {i}" for i in range(20)])
    assert len(query) <= 200 and query.endswith('"')


# ---------------------------------------------------------------- phrase gate on real items

def test_app_search_loose_results_are_gated_locally(app, profile, replay):
    routes, calls = replay
    routes["https://www.app.com.pk/"] = "app_search.xml"
    summary = run_connector(AppSearch(stagger_s=0), profile)
    stored = WatchItem.query.all()
    rows = {row.title_raw: row.matched_field for row in stored}
    assert summary["fetched"] == 10
    # APP returned 10 items for its loose word search; 4 contain a profile phrase.
    assert summary["matched"] == 4
    assert rows["President Zardari extends greetings to Sikh community on Baba Guru Nanak Dev Ji’s birth anniversary"] == "title"
    # Title says only "President"; the phrase is in the first body sentence.
    assert rows["GoP committed to protecting constitutional rights of all citizens: President"] == "body"
    # Two different URLs carry the same headline; both are kept (dedupe is on URL).
    assert sum(1 for row in stored if row.title_raw.startswith("President Asif Ali Zardari in a meeting")) == 2
    # Loose hits APP returned for the word "president" that name no profile phrase:
    assert not any(t.startswith("Pakistan urges halt to energy grids") for t in rows)
    assert "HCCI delegation visits ABAD office" not in rows  # body: "...led by its President..."
    assert calls[0][1] == {"feed": "rss2", "s": "President Zardari"}


def test_urdu_near_miss_vice_president_is_rejected(app, profile, replay):
    routes, _ = replay
    routes["https://api.gdeltproject.org/"] = "gdelt_artlist.json"
    run_connector(GdeltDoc(), profile)
    stored = [row.title_raw for row in WatchItem.query.all()]
    assert not any("نائب صدر" in title for title in stored)  # "US vice president": not صدر مملکت


def test_urdu_radio_headline_matches_title_phrase(app, profile, replay):
    routes, _ = replay
    routes["https://urdu.radio.gov.pk/"] = "radio_ur_newslist_70.html"
    connector = RadioPakistanUr(page_gap_s=0)
    connector.pages = ("/newslist/70",)
    summary = run_connector(connector, profile)
    row = WatchItem.query.one()
    assert summary["matched"] == 1
    assert row.title_raw.startswith("صدر اور وزیراعظم")
    assert row.matched_field == "title" and row.lang == "ur"
    assert row.matched_phrase_text == "صدر اور وزیراعظم"
    assert row.published_at is None and row.first_seen_at is not None


def test_youtube_other_presidents_are_rejected(app, profile, replay, monkeypatch):
    monkeypatch.setenv("YOUTUBE_API_KEY", "test-key-not-real")
    routes, calls = replay
    routes["https://www.googleapis.com/youtube/v3/search"] = "youtube_search.json"
    summary = run_connector(YouTubeSearch(), profile)
    assert summary["fetched"] == 25 and summary["matched"] == 0
    assert WatchItem.query.count() == 0
    assert calls[0][1]["relevanceLanguage"] == "en"


def test_gnews_matches_only_the_profile_phrase(app, profile, replay, monkeypatch):
    monkeypatch.setenv("GNEWS_API_KEY", "test-key-not-real")
    routes, calls = replay
    routes["https://gnews.io/"] = "gnews_search.json"
    summary = run_connector(GNewsSearch(), profile)
    titles = [row.title_raw for row in WatchItem.query.all()]
    assert summary["fetched"] == 10
    assert titles == ["President Zardari calls for broader trade and investment ties with Portugal"]
    assert calls[0][1]["lang"] == "en" and calls[0][1]["country"] == "pk"
    assert "test-key-not-real" not in (WatchFetchLog.query.one().error_text or "")


def test_mastodon_items_are_keyed_on_url_with_html_stripped(app, profile, replay):
    routes, calls = replay
    routes["https://mastodon.social/"] = "mastodon_tag_pakistan.json"
    summary = run_connector(MastodonTags(tag_gap_s=0), profile)
    assert summary["fetched"] == 20
    assert calls[0][0].endswith("/timelines/tag/PresidentZardari")
    for row in WatchItem.query.all():
        assert row.url.startswith("https://") and "<" not in row.title_raw


@pytest.mark.parametrize("connector_cls, prefix, name, expect_fetched", [
    (AppFeed, "https://www.app.com.pk/feed/", "app_feed.xml", 10),
    (ExpressUrdu, "https://www.express.pk/", "express_feed.xml", 50),
    (DawnHome, "https://www.dawn.com/", "dawn_home.xml", 27),
    (RadioPakistanEn, "https://www.radio.gov.pk/", "radio_en_newslist_1.html", 12),
])
def test_feed_connectors_log_every_run(app, profile, replay, connector_cls, prefix, name, expect_fetched):
    routes, _ = replay
    routes[prefix] = name
    connector = connector_cls(page_gap_s=0) if connector_cls is RadioPakistanEn else connector_cls()
    if connector_cls is RadioPakistanEn:
        connector.pages = ("/newslist/1",)
    summary = run_connector(connector, profile)
    log = WatchFetchLog.query.one()
    assert log.status == "ok" and log.http_status == 200
    assert log.items_fetched == expect_fetched == summary["fetched"]
    assert log.items_matched == summary["matched"]


def test_dawn_phrase_can_match_in_body_only(app, replay):
    """content:encoded is read: a phrase only in the body matches with matched_field='body'."""
    save_profile({"office_title": "body test", "phrases": [
        {"phrase": "Pakistan Electronic Media Regulatory Authority", "script": "en", "is_primary": True}]})
    routes, _ = replay
    routes["https://www.dawn.com/"] = "dawn_home.xml"
    run_connector(DawnHome(), active_profile())
    row = WatchItem.query.one()
    assert row.title_raw.startswith("Pemra bans ads")  # title has only the acronym
    assert row.matched_field == "body"


def test_second_run_dedupes_on_url(app, profile, replay):
    routes, _ = replay
    routes["https://www.app.com.pk/"] = "app_search.xml"
    run_connector(AppSearch(stagger_s=0), profile)
    second = run_connector(AppSearch(stagger_s=0), profile)
    assert WatchItem.query.count() == 4
    assert second["stored"] == 0 and second["matched"] == 4


# ---------------------------------------------------------------- empty profile, missing keys

def test_empty_profile_fetches_nothing_and_logs_skipped(app, replay):
    _, calls = replay
    summary = run_connector(AppFeed(), active_profile())
    assert active_profile() is None
    assert summary["status"] == "skipped" and calls == []
    assert WatchItem.query.count() == 0
    log = WatchFetchLog.query.one()
    assert log.status == "skipped" and "no active watch profile" in log.error_text


@pytest.mark.parametrize("connector_cls, env", [(GNewsSearch, "GNEWS_API_KEY"), (YouTubeSearch, "YOUTUBE_API_KEY")])
def test_missing_key_is_skipped_and_logged(app, profile, replay, monkeypatch, connector_cls, env):
    monkeypatch.delenv(env, raising=False)
    _, calls = replay
    summary = run_connector(connector_cls(), profile)
    assert summary["status"] == "skipped" and calls == []
    assert f"{env} is not set" in WatchFetchLog.query.one().error_text


def test_throttled_gdelt_is_logged_as_throttled_not_zero(app, profile, replay):
    routes, _ = replay
    routes["https://api.gdeltproject.org/"] = "gdelt_throttle_probe.txt"
    summary = run_connector(GdeltDoc(), profile)
    log = WatchFetchLog.query.one()
    assert summary["status"] == "throttled" and log.status == "throttled"
    assert log.http_status == 429


def test_watch_never_touches_social_post_sentiment(app, profile, replay):
    from database.db import db

    db.session.add(SocialPost(source="Dawn News", text="President Zardari meets delegation", sentiment="negative"))
    db.session.commit()
    routes, _ = replay
    routes["https://www.app.com.pk/"] = "app_search.xml"
    run_connector(AppSearch(stagger_s=0), profile)
    assert SocialPost.query.one().sentiment == "negative"
