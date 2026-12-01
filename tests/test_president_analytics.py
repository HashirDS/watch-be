"""Stage 5 trending formula and gates, Stage 6 cluster gate, and the /api/president views.

Cluster tests use items replayed from the recorded live fixtures, never invented rows.
"""
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest

from database.db import db
from database.models import WatchFetchLog, WatchItem, WatchKeywordWindow
from services.president import analytics
from services.president.analytics import direction, terms_for, trending
from services.president.connectors.feeds import DawnHome
from services.president.connectors.gdelt import GdeltDoc
from services.president.connectors.keyed import GNewsSearch
from services.president.profile import active_profile, save_profile
from services.president.runner import run_connector
from services.president.text import normalise

from tests.test_president_connectors import TEST_PROFILE, replay  # noqa: F401 (fixture)


def row(term, count, sources):
    return SimpleNamespace(term=term, term_norm=term, script="en", concept_id=None,
                           count=count, distinct_sources=sources)


# ---------------------------------------------------------------- Stage 5 formula + gates

def test_score_formula_uses_alpha_three():
    assert direction(6, 0)[1] == pytest.approx((6 + 3) / (0 + 3))
    assert direction(10, 4)[1] == pytest.approx(13 / 7)


@pytest.mark.parametrize("cur, prev, expected", [
    (6, 0, "new"), (10, 4, "rising"), (5, 5, "steady"), (2, 8, "falling"),
])
def test_direction_labels(cur, prev, expected):
    assert direction(cur, prev)[0] == expected


def test_trending_gates_on_count_and_distinct_sources():
    current = [row("budget", 6, 3), row("ordinance", 6, 2), row("visit", 4, 3), row("senate", 10, 4)]
    previous = [row("senate", 4, 3), row("tariff", 8, 3)]
    terms, low = trending(current, previous, window_items=12)
    by_term = {t["term"]: t for t in terms}
    assert not low
    assert set(by_term) == {"budget", "senate", "tariff"}  # ordinance: 2 sources; visit: count 4
    assert by_term["budget"]["direction"] == "new"
    assert by_term["senate"]["direction"] == "rising"
    assert by_term["tariff"]["direction"] == "falling" and by_term["tariff"]["count"] == 0


def test_low_total_volume_returns_low_volume_not_noise():
    terms, low = trending([row("budget", 4, 4)], [], window_items=4)
    assert low is True and terms == []


def test_nothing_passing_the_gate_is_low_volume():
    terms, low = trending([row("budget", 2, 1)], [], window_items=9)
    assert low is True and terms == []


# ---------------------------------------------------------------- tokenising

def test_terms_are_script_aware_with_bigrams_and_no_profile_words():
    stop = {"latin": {"the", "of"}, "ur": {"کی", "نے"}}
    blocked = {"zardari", "president", "president zardari"}
    terms = terms_for(normalise("President Zardari opens the trade corridor"), stop, blocked)
    assert terms == {"opens", "trade", "corridor", "trade corridor"}
    urdu = terms_for(normalise("صدر مملکت نے تجارتی راہداری کا افتتاح کیا"), stop, {"صدر", "مملکت", "صدر مملکت"})
    assert "تجارتی راہداری" in urdu and "نے" not in urdu and "صدر" not in urdu


def test_bigrams_do_not_span_a_dropped_stopword():
    terms = terms_for(normalise("trade of corridor"), {"latin": {"of"}, "ur": set()}, set())
    assert "trade corridor" not in terms


# ---------------------------------------------------------------- Stage 6 on real items

@pytest.fixture()
def huang_items(app, replay):  # noqa: F811
    """The Nvidia/Jensen Huang story as served live by Dawn, GDELT and GNews on 2026-11-24."""
    save_profile({"office_title": "cluster test", "phrases": [
        {"phrase": "Huang", "script": "en", "is_primary": True}]})
    routes, _ = replay
    routes["https://www.dawn.com/"] = "dawn_home.xml"
    routes["https://api.gdeltproject.org/"] = "gdelt_artlist.json"
    routes["https://gnews.io/"] = "gnews_search.json"
    import os
    os.environ.setdefault("GNEWS_API_KEY", "test-key-not-real")
    for connector in (DawnHome(), GdeltDoc(), GNewsSearch()):
        run_connector(connector, active_profile())
    # IDF background: every recorded headline, stored as SocialPost like the live RSS collector does.
    from database.models import SocialPost
    from services.president.connectors.feeds import parse_rss
    from services.president.connectors.radio import parse_radio_list
    from tests.test_president_connectors import FIX

    background = []
    for name, lang in (("app_feed.xml", "en"), ("app_search.xml", "en"), ("dawn_home.xml", "en"), ("express_feed.xml", "ur")):
        background += [item.title for item in parse_rss((FIX / name).read_bytes(), "bg", lang)[0]]
    for name, url in (("radio_en_newslist_1.html", "https://www.radio.gov.pk/x"),
                      ("radio_ur_newslist_70.html", "https://urdu.radio.gov.pk/x")):
        background += [item.title for item in parse_radio_list((FIX / name).read_bytes(), url, "bg", None)]
    db.session.add_all(SocialPost(source="fixture", text=title[:500], created_at=datetime.utcnow()) for title in background)
    db.session.commit()
    return WatchItem.query.all()


def test_real_story_is_clustered_and_labelled_from_its_terms(huang_items):
    # Gate relaxed to 1 domain only to show what the clustering itself finds in the real items.
    clusters = analytics.cluster_items(huang_items, min_domains=1)
    top = clusters[0]
    assert top["member_count"] == 6
    assert top["label"] == "ceo · jensen · nvidia"
    assert "huang" not in top["top_terms"]  # the profile phrase is never a label term
    assert len(top["samples"]) == 2 and top["samples"][0].domain_or_account != top["samples"][1].domain_or_account


def test_cluster_minimum_domains_gate_returns_fewer_never_pads(huang_items):
    # The real 6-item story above comes from only 2 domains (thenews.com.pk, dawn.com):
    # it does not meet the >=3 distinct domains gate, so no narrative is returned.
    domains = {item.domain_or_account for item in huang_items}
    assert len(domains) >= 3  # the pool spans more domains, but no cluster does
    assert analytics.cluster_items(huang_items) == []


def test_no_items_no_clusters(app):
    assert analytics.cluster_items([]) == []


# ---------------------------------------------------------------- API: empty profile

def test_empty_profile_api_states(client, auth):
    profile = client.get("/api/president/profile", headers=auth).get_json()
    assert profile == {"configured": False, "profile": None, "concepts": []}
    series = client.get("/api/president/timeseries?hours=24&bucket=60m", headers=auth).get_json()
    assert series["configured"] is False
    assert len(series["buckets"]) == 24  # explicit zero buckets, none omitted
    assert all(b["total"] == 0 for b in series["buckets"])
    keywords = client.get("/api/president/keywords?window=60m", headers=auth).get_json()
    assert keywords["low_volume"] is True and keywords["terms"] == []
    narratives = client.get("/api/president/narratives?hours=24", headers=auth).get_json()
    assert narratives["narratives"] == [] and "Nothing is padded" in narratives["note"]
    assert client.get("/api/president/items", headers=auth).get_json()["total"] == 0


def test_throttled_bucket_is_marked(client, auth, app):
    logged = datetime.utcnow() - timedelta(minutes=5)
    db.session.add(WatchFetchLog(source_name="GDELT DOC", started_at=logged,
                                 status="throttled", http_status=429, items_fetched=0, items_matched=0))
    db.session.commit()
    series = client.get("/api/president/timeseries?hours=3", headers=auth).get_json()
    # The bucket that holds the logged time (5 minutes ago can be the previous hour just after :00).
    parse = lambda s: datetime.fromisoformat(s.replace("Z", ""))  # noqa: E731
    bucket = next(b for b in series["buckets"] if parse(b["start"]) <= logged < parse(b["end"]))
    assert bucket["sources_throttled"] == ["GDELT DOC"] and bucket["total"] == 0


# ---------------------------------------------------------------- API: traceability

def test_dashboard_numbers_trace_to_items(client, auth, huang_items):
    series = client.get("/api/president/timeseries?hours=48", headers=auth).get_json()
    listed = client.get("/api/president/items?hours=49&per_page=200", headers=auth).get_json()
    assert series["totals"]["total"] == sum(b["total"] for b in series["buckets"])
    for bucket in series["buckets"]:
        if bucket["total"]:
            q = f"/api/president/items?start={bucket['start']}&end={bucket['end']}&per_page=200"
            assert client.get(q, headers=auth).get_json()["total"] == bucket["total"]
    narratives = client.get("/api/president/narratives?hours=48", headers=auth).get_json()
    for narrative in narratives["narratives"]:
        ids = ",".join(str(i) for i in narrative["member_ids"])
        q = f"/api/president/items?hours=49&ids={ids}&per_page=200"
        assert client.get(q, headers=auth).get_json()["total"] == narrative["member_count"]
    assert listed["total"] >= series["totals"]["total"]


def _after_newest(hours):
    """A 'now' just after the newest recorded item, so recorded fixtures never age out."""
    newest = max((i.published_at or i.first_seen_at) for i in WatchItem.query.all())
    return max(newest, datetime.utcnow() - timedelta(days=3650)) + timedelta(hours=hours)


def test_keyword_counts_trace_to_items(client, auth, huang_items):
    """Each stored window count equals GET /items?start=..&end=..&term=.. for that window."""
    analytics.refresh_keyword_windows(now=_after_newest(1), windows=72)
    rows = WatchKeywordWindow.query.order_by(WatchKeywordWindow.count.desc()).limit(15).all()
    assert rows
    for row in rows:
        start = row.window_start.isoformat() + "Z"
        end = row.window_end.isoformat() + "Z"
        listed = client.get(f"/api/president/items?start={start}&end={end}&term={row.term}&per_page=200",
                            headers=auth).get_json()
        assert listed["total"] == row.count, row.term


def test_keyword_windows_are_persisted(app, huang_items):
    stored = analytics.refresh_keyword_windows(now=_after_newest(2), windows=72)
    assert stored == WatchKeywordWindow.query.count() > 0


# ---------------------------------------------------------------- API: profile CRUD

def test_profile_crud_round_trip(client, auth):
    created = client.post("/api/president/profile", headers=auth, json={
        "office_title": "operator title", "phrases": [
            {"phrase": "صدرِ مملکت", "script": "ur", "is_primary": True},
            {"phrase": "Example Phrase", "script": "en", "use_as_tag": True},
        ],
        "concepts": [{"label": "concept", "aliases": [
            {"surface": "corridor", "script": "en"}, {"surface": "راہداری", "script": "ur"}]}],
    })
    assert created.status_code == 201
    body = created.get_json()
    norms = {p["phrase_norm"] for p in body["profile"]["phrases"]}
    assert norms == {"صدر مملکت", "example phrase"}  # ezafe stripped in the stored norm
    assert len(body["concepts"][0]["aliases"]) == 2
    updated = client.put("/api/president/profile", headers=auth, json={"office_title": "renamed", "phrases": []})
    assert updated.status_code == 200 and updated.get_json()["profile"]["phrases"] == []
    assert client.get("/api/president/profile", headers=auth).get_json()["configured"] is False


def test_profile_validation(client, auth):
    assert client.post("/api/president/profile", headers=auth, json={"phrases": []}).status_code == 400
    bad = client.post("/api/president/profile", headers=auth, json={
        "office_title": "t", "phrases": [{"phrase": "x", "script": "fr"}]})
    assert bad.status_code == 400


def test_profile_write_needs_strategic_role(client, app):
    from api.auth import issue_token
    from database.models import User

    user = User(username="fieldworker", password_hash="x", role="field")
    db.session.add(user)
    db.session.commit()
    headers = {"Authorization": f"Bearer {issue_token(user)}"}
    assert client.post("/api/president/profile", headers=headers, json={"office_title": "t"}).status_code == 403
    db.session.delete(user)
    db.session.commit()


# ---------------------------------------------------------------- health endpoint

def test_health_sources_lists_watch_connectors_and_keeps_existing_shape(client, auth, app):
    from services import sources

    sources.record_ok("rss:Dawn News", 10)
    body = client.get("/api/health/sources", headers=auth).get_json()
    assert {"checked_at", "healthy", "failing", "sources"} <= set(body)
    dawn = body["sources"]["rss:Dawn News"]
    assert dawn["status"] == "ok" and dawn["items_fetched"] == 10 and dawn["items_matched"] is None
    gdelt = body["sources"]["president:GDELT DOC"]
    assert {"last_status", "last_run_at", "items_fetched", "items_matched", "throttle_count_24h"} <= set(gdelt)
    assert body["sources"]["president:Reddit search (unverified)"]["status"] == "disabled"
    assert body["sources"]["president:Bluesky search"]["enabled"] is True


# ---------------------------------------------------------------- keyword summary / history

def _bring_to_now():
    """Shift every recorded item so the newest is one hour old, keeping their spacing.

    The fixtures are real recorded responses with real dates; endpoints that look back a fixed
    number of hours from now would otherwise lose them as the calendar moves on.
    """
    rows = WatchItem.query.all()
    newest = max((i.published_at or i.first_seen_at) for i in rows)
    delta = datetime.utcnow() - timedelta(hours=1) - newest
    for row in rows:
        if row.published_at:
            row.published_at += delta
        row.first_seen_at += delta
    db.session.commit()


def test_keyword_summary_counts_and_stance_trace_to_items(client, auth, huang_items):
    _bring_to_now()
    body = client.get("/api/president/keywords/summary?hours=168&limit=15", headers=auth).get_json()
    assert body["items_considered"] == len(huang_items)
    assert body["terms"] and "huang" not in {t["term"] for t in body["terms"]}
    for row in body["terms"]:
        base = f"/api/president/items?start={body['start']}&end={body['end']}&term={row['term']}&per_page=200"
        assert client.get(base, headers=auth).get_json()["total"] == row["count"], row["term"]
        for stance, n in row["stance"].items():
            q = f"{base}&stance={stance}"
            assert client.get(q, headers=auth).get_json()["total"] == n


def test_keyword_history_has_every_hour_and_matches_summary(client, auth, huang_items):
    _bring_to_now()
    hist = client.get("/api/president/keywords/history?term=nvidia&hours=168", headers=auth).get_json()
    assert len(hist["points"]) == 168  # zero hours included, none omitted
    summary = client.get("/api/president/keywords/summary?hours=168&limit=200", headers=auth).get_json()
    nvidia = next(t for t in summary["terms"] if t["term"] == "nvidia")
    assert sum(p["count"] for p in hist["points"]) == nvidia["count"]
    assert client.get("/api/president/keywords/history", headers=auth).status_code == 400


def test_keyword_endpoints_empty_profile(client, auth):
    body = client.get("/api/president/keywords/summary", headers=auth).get_json()
    assert body["configured"] is False and body["terms"] == [] and body["items_considered"] == 0
