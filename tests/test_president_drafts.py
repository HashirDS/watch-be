"""Response drafts: local LLM mocked; never posts; graceful when the model is off."""
from datetime import datetime

import pytest
import requests

from services.president import tone


@pytest.fixture(autouse=True)
def model_up(monkeypatch):
    """The model reachability probe answers unless a test says otherwise."""
    tone._status.update(reachable=None, checked_at=0.0, last_ok=None, error=None)

    class Up:
        status_code = 200

        def raise_for_status(self):
            return None

    monkeypatch.setattr(requests, "get", lambda *a, **k: Up())

from database.db import db
from database.models import WatchItem
from services.president.profile import save_profile


class FakeResponse:
    def __init__(self, payload):
        self.payload = payload

    def raise_for_status(self):
        pass

    def json(self):
        return self.payload


def seed(app):
    save_profile({"office_title": "President of Pakistan", "phrases": [{"phrase": "Zardari", "script": "en", "is_primary": True}]})
    db.session.add(WatchItem(
        source_name="YouTube search", url="https://y/1", title_raw="Asif Ali Zardari Is the Biggest Beneficiary of the 27th Amendment",
        title_norm="asif ali zardari is the biggest beneficiary of the 27th amendment", lang="en", first_seen_at=datetime.utcnow(),
        matched_phrase_text="x", matched_field="title", stance="neutral", stance_confidence=0, stance_method="l",
        domain_or_account="d", tone="criticism"))
    db.session.commit()


def test_draft_uses_local_model_and_returns_clean_fields(client, auth, app, monkeypatch):
    seed(app)
    monkeypatch.setenv("PRESIDENT_LLM_URL", "http://llm.test:11434")
    sent = {}

    def fake_post(url, json=None, timeout=None):
        sent.update(json)
        return FakeResponse({"response": '{"summary": "s", "facts_to_verify": ["f"], "response_angles": ["a"],'
                                          ' "hooks": ["h"], "posts": [{"platform": "X", "lang": "en", "text": "t"}],'
                                          ' "hashtags": ["Pakistan Constitution"], "keywords": ["k"]}'})

    monkeypatch.setattr(requests, "post", fake_post)
    body = client.post("/api/president/drafts", headers=auth, json={"term": "27th amendment"}).get_json()
    assert body["based_on"] == 1 and body["posts"][0]["text"] == "t"
    assert body["hashtags"] == ["#PakistanConstitution"]
    assert "Biggest Beneficiary" in sent["prompt"] and "never invent" in sent["prompt"]
    assert "Nothing is posted" in body["notice"]


def test_draft_without_model_uses_template_from_real_items(client, auth, app, monkeypatch):
    seed(app)
    monkeypatch.delenv("PRESIDENT_LLM_URL", raising=False)

    def boom(*_a, **_k):
        raise AssertionError("no model call expected")

    monkeypatch.setattr(requests, "post", boom)
    r = client.post("/api/president/drafts", headers=auth, json={"term": "27th amendment"})
    body = r.get_json()
    assert r.status_code == 200 and body["method"] == "template_v1"
    titles = {i["title"] for i in body["source_items"]}
    assert body["facts_to_verify"] and all(any(t[:40] in f for t in titles) for f in body["facts_to_verify"])
    assert all("[" in p["text"] for p in body["posts"])  # every claim is a blank to fill, never invented
    assert str(body["based_on"]) in body["summary"]


def test_draft_with_unreachable_model_falls_back_to_template(client, auth, app, monkeypatch):
    seed(app)
    monkeypatch.setenv("PRESIDENT_LLM_URL", "http://llm.test:11434")
    tone._status.update(reachable=None, checked_at=0.0)
    monkeypatch.setattr(requests, "get", lambda *a, **k: (_ for _ in ()).throw(requests.ConnectionError()))
    r = client.post("/api/president/drafts", headers=auth, json={"term": "27th amendment"})
    assert r.status_code == 200 and r.get_json()["method"] == "template_v1"


def test_draft_needs_term_or_ids(client, auth, app):
    assert client.post("/api/president/drafts", headers=auth, json={}).status_code == 400
