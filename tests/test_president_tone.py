"""Tone (mockery / criticism / praise / neutral), the mockery cues, and the counter-narrative
and mockery endpoints. Headlines are real ones from the live run of 2026-11-24."""
from datetime import datetime

import pytest
import requests

from database.db import db
from database.models import WatchItem
from services.president import tone
from services.president.text import normalise
from services.president.profile import save_profile


@pytest.fixture(autouse=True)
def model_up(monkeypatch):
    """The reachability probe (GET /api/tags) answers; each test starts with a fresh status."""
    tone._status.update(reachable=None, checked_at=0.0, last_ok=None, error=None)
    monkeypatch.setattr(requests, "get", lambda *a, **k: FakeResponse({"models": []}))


def make_item(title, url, stance="neutral", tone_label=None, domain="example.org", phrase="x", lang="en"):
    row = WatchItem(
        source_name="test", url=url, title_raw=title, title_norm=normalise(title), lang=lang,
        first_seen_at=datetime.utcnow(), matched_phrase_text=phrase, matched_field="title", stance=stance,
        stance_confidence=0, stance_method="lexicon_v1", domain_or_account=domain, tone=tone_label,
    )
    db.session.add(row)
    db.session.commit()
    return row


class FakeResponse:
    def __init__(self, payload, status=200):
        self.payload, self.status_code = payload, status

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(str(self.status_code))

    def json(self):
        return self.payload


# ---- cues -------------------------------------------------------------------------

@pytest.mark.parametrize("title, cue", [
    ("Dar-e-Nijaat | Benazir & Zardari Lookalikes? | #darenijaat #drama", "lookalikes"),
    ("Asif Ali Zardari memes compilation", "memes"),
    ("صدر پر طنز کی ویڈیو وائرل", "طنز"),
    ("Zardari sahab ka mazaq 😂", "😂"),
])
def test_mockery_cues_fire_on_whole_words(title, cue):
    assert cue in tone.mockery_cues(title)


def test_mockery_cue_does_not_fire_inside_other_words():
    assert tone.mockery_cues("President meets trollope society") == []  # "troll" inside a word
    assert tone.mockery_cues("President Zardari signs key legislative bills into law") == []


# ---- LLM path (HTTP mocked) -------------------------------------------------------

def test_llm_label_is_stored_with_method_and_reason(app, monkeypatch):
    monkeypatch.setenv("PRESIDENT_LLM_URL", "http://llm.test:11434")
    monkeypatch.setenv("PRESIDENT_LLM_MODEL", "gemma3:12b")
    calls = []

    def fake_post(url, json=None, timeout=None):
        calls.append((url, json["model"]))
        return FakeResponse({"response": '{"label": "mockery", "reason": "ridicules the president as a drama character"}'})

    monkeypatch.setattr(requests, "post", fake_post)
    row = make_item("'Jawani Ke Asif Ali Zardari Ki Yaad Aa Gayi!'", "https://e.org/1")
    assert tone.classify_pending()["decided"] == 1
    db.session.refresh(row)
    assert (row.tone, row.tone_method) == ("mockery", "llm:gemma3:12b")
    assert "ridicules" in row.tone_reason
    assert calls == [("http://llm.test:11434/api/generate", "gemma3:12b")]


# ---- endpoints trace to /items ------------------------------------------------------

@pytest.fixture()
def mixed(app):
    save_profile({"office_title": "tone test", "phrases": [{"phrase": "Zardari", "script": "en", "is_primary": True}]})
    rows = [
        make_item("Benazir & Zardari Lookalikes? drama", "https://a.org/1", tone_label="mockery", domain="a.org"),
        make_item("Zardari memes go viral", "https://b.org/2", domain="b.org"),  # cue only
        make_item("Javed Akhtar has criticised Zardari over remarks", "https://c.org/3", tone_label="criticism", domain="c.org"),
        make_item("Lawmakers criticised Zardari ordinance", "https://d.org/4", stance="against", domain="d.org"),
        make_item("Zardari felicitates Oman's Sultan", "https://e.org/5", tone_label="neutral", domain="e.org"),
    ]
    rows[1].mockery_cues = "memes"
    db.session.commit()
    return rows


def test_mockery_endpoint_counts_trace_to_items(client, auth, mixed):
    body = client.get("/api/president/mockery?hours=24", headers=auth).get_json()
    assert body["count"] == 2 and body["matched_items"] == 5
    listed = client.get("/api/president/items?hours=24&mockery=1&per_page=200", headers=auth).get_json()
    assert listed["total"] == body["count"]
    assert {i["url"] for i in body["items"]} == {"https://a.org/1", "https://b.org/2"}


def test_counter_narratives_pool_traces_to_items(client, auth, mixed):
    body = client.get("/api/president/counter-narratives?hours=24", headers=auth).get_json()
    assert body["pool"] == 4  # mockery x2, criticism tone, against stance
    assert body["split"] == {"against_stance": 1, "criticism_tone": 1, "mockery": 2}
    listed = client.get("/api/president/items?hours=24&critical=1&per_page=200", headers=auth).get_json()
    assert listed["total"] == body["pool"]
    assert body["narratives"] == [] and "narrative gate" in body["note"]
    for theme in body["themes"]:
        q = f"/api/president/items?hours=24&critical=1&term={theme['term']}&per_page=200"
        assert client.get(q, headers=auth).get_json()["total"] == theme["count"]


def test_empty_profile_new_endpoints(client, auth):
    for path in ("/api/president/mockery", "/api/president/counter-narratives"):
        body = client.get(path, headers=auth).get_json()
        assert body["matched_items"] == 0 and body["items"] == [] and body["note"]


# ---- rules: no model needed -------------------------------------------------------------

def _no_model(monkeypatch):
    monkeypatch.delenv("PRESIDENT_LLM_URL", raising=False)

    def boom(*_a, **_k):
        raise AssertionError("no model call expected")

    monkeypatch.setattr(requests, "post", boom)


@pytest.mark.parametrize("title, label", [
    ("The most corrupt President in the world Asif Ali Zardari", "criticism"),
    ("Lawmakers slam Zardari over ordinance", "criticism"),
    ("Zardari memes go viral", "mockery"),
    ("Nation pays tribute to Zardari, a great leader", "praise"),
    ("Zardari meets Oman's Sultan in Islamabad", "neutral"),
    ("Zardari slams India over water treaty", "neutral"),        # he is the one criticising
    ("Zardari is not corrupt, says court", "neutral"),           # negated cue
])
def test_rules_label_every_item_without_a_model(app, monkeypatch, title, label):
    _no_model(monkeypatch)
    row = make_item(title, f"https://r.org/{abs(hash(title))}", phrase="zardari")
    result = tone.classify_pending()
    db.session.refresh(row)
    assert row.tone == label, row.tone_reason
    assert row.tone_method in (tone.RULES_METHOD, tone.CUE_METHOD) and row.tone_reason
    assert result["llm"] is False and tone.pending_count() == 0


def test_urdu_rules(app, monkeypatch):
    _no_model(monkeypatch)
    row = make_item("صدر زرداری پر کرپشن کے الزامات", "https://r.org/ur1", phrase="زرداری", lang="ur")
    tone.classify_pending()
    db.session.refresh(row)
    assert row.tone == "criticism"


def test_unreachable_model_is_not_waited_on(app, monkeypatch):
    monkeypatch.setenv("PRESIDENT_LLM_URL", "http://llm.test:11434")

    def dead(*a, **k):
        raise requests.ConnectionError("offline")

    monkeypatch.setattr(requests, "get", dead)
    posts = []
    monkeypatch.setattr(requests, "post", lambda *a, **k: posts.append(a) or FakeResponse({}))
    row = make_item("President Zardari meets governor", "https://e.org/m2", phrase="zardari")
    result = tone.classify_pending()
    assert result["llm"] is False and posts == []
    db.session.refresh(row)
    assert (row.tone, row.tone_method) == ("neutral", tone.RULES_METHOD)


def test_model_refines_rule_labels_when_it_is_available(app, monkeypatch):
    monkeypatch.setenv("PRESIDENT_LLM_URL", "http://llm.test:11434")
    monkeypatch.setattr(requests, "get", lambda *a, **k: (_ for _ in ()).throw(requests.ConnectionError()))
    row = make_item("President Zardari meets governor", "https://e.org/m3", phrase="zardari")
    tone.classify_pending()
    db.session.refresh(row)
    assert row.tone_method == tone.RULES_METHOD
    tone._status["checked_at"] = 0.0
    monkeypatch.setattr(requests, "get", lambda *a, **k: FakeResponse({"models": []}))
    monkeypatch.setattr(requests, "post", lambda *a, **k: FakeResponse({"response": '{"label": "praise", "reason": "approving"}'}))
    assert tone.classify_pending()["refined"] == 1
    db.session.refresh(row)
    assert (row.tone, row.tone_method) == ("praise", "llm:gemma3:12b")


def test_unusable_model_answer_keeps_rule_label_and_is_not_retried(app, monkeypatch):
    monkeypatch.setenv("PRESIDENT_LLM_URL", "http://llm.test:11434")
    calls = []
    monkeypatch.setattr(requests, "post", lambda *a, **k: calls.append(1) or FakeResponse({"response": '{"label": "funny"}'}))
    row = make_item("Lawmakers slam Zardari over ordinance", "https://e.org/m4", phrase="zardari")
    tone.classify_pending()
    tone.classify_pending()
    db.session.refresh(row)
    assert (row.tone, row.tone_method) == ("criticism", tone.RULES_CHECKED)
    assert len(calls) == 1
