"""Optional model layer: provider choice from env, OpenAI-compatible calls, never required."""
import pytest
import requests

from services.president import llm


class Resp:
    def __init__(self, payload, status=200):
        self.payload, self.status_code = payload, status

    def raise_for_status(self):
        if self.status_code >= 400:
            err = requests.HTTPError(str(self.status_code)); err.response = self
            raise err

    def json(self):
        return self.payload


@pytest.fixture(autouse=True)
def fresh(monkeypatch):
    llm._status.update(reachable=None, checked_at=0.0, last_ok=None, error=None, provider=None)
    for name in ("PRESIDENT_LLM_PROVIDER", "PRESIDENT_LLM_MODEL", "PRESIDENT_LLM_URL", "PRESIDENT_LLM_API_URL",
                 "PRESIDENT_LLM_API_KEY", *(v[0] for v in llm.ONLINE.values())):
        monkeypatch.setenv(name, "")


def test_no_configuration_means_no_model():
    assert llm.provider() is None
    assert llm.status()["enabled"] is False
    with pytest.raises(llm.LLMUnavailable):
        llm.complete_json("x")


def test_placeholder_key_is_ignored(monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", "your_groq_api_key_here")
    assert llm.provider() is None


def test_online_key_is_preferred_over_local_ollama(monkeypatch):
    monkeypatch.setenv("PRESIDENT_LLM_URL", "http://ollama.test:11434")
    monkeypatch.setenv("GROQ_API_KEY", "gsk_real")
    p = llm.provider()
    assert (p["name"], p["base"]) == ("groq", "https://api.groq.com/openai/v1")
    monkeypatch.setenv("PRESIDENT_LLM_PROVIDER", "ollama")
    assert llm.provider()["name"] == "ollama"
    monkeypatch.setenv("PRESIDENT_LLM_PROVIDER", "none")
    assert llm.provider() is None


def test_openai_compatible_call_and_fenced_json(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    monkeypatch.setenv("PRESIDENT_LLM_MODEL", "gpt-test")
    sent = []

    def post(url, json=None, headers=None, timeout=None):
        sent.append((url, json, headers))
        return Resp({"choices": [{"message": {"content": '```json\n{"label": "neutral"}\n```'}}]})

    monkeypatch.setattr(requests, "post", post)
    assert llm.complete_json("classify") == {"label": "neutral"}
    url, body, headers = sent[0]
    assert url == "https://api.openai.com/v1/chat/completions"
    assert body["model"] == "gpt-test" and headers["Authorization"] == "Bearer sk-test"
    assert llm.label() == "llm:openai/gpt-test"


def test_retries_without_response_format_on_400(monkeypatch):
    monkeypatch.setenv("PRESIDENT_LLM_API_URL", "https://llm.example/v1")
    monkeypatch.setenv("PRESIDENT_LLM_API_KEY", "k")
    calls = []

    def post(url, json=None, headers=None, timeout=None):
        calls.append(dict(json))
        if "response_format" in json:
            return Resp({"error": "unsupported"}, 400)
        return Resp({"choices": [{"message": {"content": '{"ok": true}'}}]})

    monkeypatch.setattr(requests, "post", post)
    assert llm.complete_json("x") == {"ok": True}
    assert "response_format" in calls[0] and "response_format" not in calls[1]


def test_bad_key_shows_in_status(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "bad")
    monkeypatch.setattr(requests, "get", lambda *a, **k: Resp({}, 401))
    st = llm.status()
    assert st["enabled"] and st["provider"] == "gemini" and st["reachable"] is False
    assert "401" in st["error"]


def test_tone_uses_online_model_when_configured(app, monkeypatch):
    from datetime import datetime

    from database.db import db
    from database.models import WatchItem
    from services.president import tone

    monkeypatch.setenv("GROQ_API_KEY", "gsk_real")
    monkeypatch.setattr(requests, "get", lambda *a, **k: Resp({"data": []}))
    monkeypatch.setattr(requests, "post", lambda *a, **k: Resp(
        {"choices": [{"message": {"content": '{"label": "criticism", "reason": "accuses him"}'}}]}))
    row = WatchItem(source_name="t", url="https://x.org/1", title_raw="Zardari meets envoy", title_norm="zardari meets envoy",
                    lang="en", first_seen_at=datetime.utcnow(), matched_phrase_text="zardari", matched_field="title",
                    stance="neutral", stance_confidence=0, stance_method="t", domain_or_account="x.org")
    db.session.add(row); db.session.commit()
    result = tone.classify_pending()
    db.session.refresh(row)
    assert result["refined"] == 1
    assert (row.tone, row.tone_method) == ("criticism", "llm:groq/llama-3.1-8b-instant")
