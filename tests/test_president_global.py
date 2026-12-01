"""International feeds, origin country, GNews worldwide scope, and /breakdown.
Fixtures recorded live 2026-11-24."""
import sys
from datetime import datetime
from pathlib import Path

import pytest

from database.db import db
from database.models import WatchItem
from services.president.connectors.feeds import INTERNATIONAL_FEEDS, news_feed_connectors
from services.president.connectors.gdelt import GdeltDoc
from services.president.connectors.keyed import GNewsSearch, country_name
from services.president.profile import active_profile, save_profile
from services.president.runner import run_connector

from tests.test_president_connectors import TEST_PROFILE, replay  # noqa: F401 (fixture)

sys.path.insert(0, str(Path(__file__).parent / "fixtures" / "president"))
from record import feed_fixture_name  # noqa: E402

# A word that appears in today's international headlines, to exercise the gate (tests only).
GLOBAL_PROFILE = {"office_title": "global test", "phrases": [
    {"phrase": "Trump", "script": "en", "is_primary": True}, {"phrase": "Pakistan", "script": "en"}]}


@pytest.mark.parametrize("name, url, lang, interval, country", INTERNATIONAL_FEEDS, ids=[f[0] for f in INTERNATIONAL_FEEDS])
def test_each_international_feed_runs_and_stores_its_country(app, replay, name, url, lang, interval, country):  # noqa: F811
    save_profile(GLOBAL_PROFILE)
    routes, _ = replay
    routes[url] = feed_fixture_name(name)
    connector = next(c for c in news_feed_connectors() if c.name == name)
    assert connector.origin_country == country and connector.respect_robots
    summary = run_connector(connector, active_profile())
    assert summary["status"] == "ok" and summary["fetched"] > 0
    assert {r.origin_country for r in WatchItem.query.all()} <= {country}


def test_pakistani_feeds_default_to_pakistan():
    countries = {c.name: c.origin_country for c in news_feed_connectors()}
    assert countries["Jang"] == countries["Dawn Pakistan"] == "Pakistan"
    assert countries["BBC Asia"] == "United Kingdom" and countries["The Diplomat"] == "United States"


def test_gdelt_items_carry_sourcecountry(app, replay):  # noqa: F811
    save_profile(GLOBAL_PROFILE)
    routes, _ = replay
    routes["https://api.gdeltproject.org/"] = "gdelt_artlist.json"
    run_connector(GdeltDoc(), active_profile())
    assert {r.origin_country for r in WatchItem.query.all()} == {"Pakistan"}  # query was sourcecountry:PK


def test_gnews_alternates_pakistan_and_worldwide(app, replay, monkeypatch):  # noqa: F811
    monkeypatch.setenv("GNEWS_API_KEY", "test-key-not-real")
    save_profile(TEST_PROFILE)
    routes, calls = replay
    routes["https://gnews.io/"] = "gnews_search.json"
    connector = GNewsSearch()
    run_connector(connector, active_profile())
    run_connector(connector, active_profile())
    assert calls[0][1].get("country") == "pk" and "country" not in calls[1][1]
    assert {r.origin_country for r in WatchItem.query.all()} == {"Pakistan"}  # source.country "pk"


def test_country_codes():
    assert country_name("pk") == "Pakistan" and country_name("in") == "India"
    assert country_name("xx") == "XX" and country_name(None) is None


def make(url, source, country):
    db.session.add(WatchItem(
        source_name=source, url=url, title_raw="t", title_norm="t", lang="en", first_seen_at=datetime.utcnow(),
        matched_phrase_text="x", matched_field="title", stance="neutral", stance_confidence=0,
        stance_method="lexicon_v1", domain_or_account="d", origin_country=country))


def test_breakdown_counts_trace_to_items(client, auth, app):
    save_profile(GLOBAL_PROFILE)
    make("https://a/1", "Dawn home", "Pakistan")
    make("https://a/2", "Jang", "Pakistan")
    make("https://b/1", "BBC World", "United Kingdom")
    make("https://c/1", "NDTV World", "India")
    make("https://d/1", "Bluesky search", None)
    make("https://e/1", "GDELT DOC", None)
    db.session.commit()
    body = client.get("/api/president/breakdown?hours=24", headers=auth).get_json()
    assert body["origin"] == {"pakistan": 2, "international": 2, "social": 1, "unknown": 1}
    assert {c["country"]: c["count"] for c in body["international_by_country"]} == {"United Kingdom": 1, "India": 1}
    for group, n in body["origin"].items():
        listed = client.get(f"/api/president/items?hours=24&origin={group}&per_page=200", headers=auth).get_json()
        assert listed["total"] == n, group
    assert client.get("/api/president/items?hours=24&origin=India", headers=auth).get_json()["total"] == 1
    assert len(body["latest"]) == 6


def test_backfill_sets_fixed_country_for_old_rows(app):
    from services.president.analytics import backfill_origin_country

    save_profile(GLOBAL_PROFILE)
    make("https://old/1", "Dawn home", None)
    make("https://old/2", "GDELT DOC", None)
    db.session.commit()
    backfill_origin_country()
    rows = {r.source_name: r.origin_country for r in WatchItem.query.all()}
    assert rows == {"Dawn home": "Pakistan", "GDELT DOC": None}
