"""One door to an optional language model: online (API key) or local (Ollama).

Nothing in Presidential Watch needs a model: tone has a rule classifier and drafts have a
template. A model only refines tone labels and writes fuller drafts when one is configured.

Provider choice, first match wins:
  1. PRESIDENT_LLM_PROVIDER = openai | groq | gemini | openrouter | deepseek | mistral |
     together | custom | ollama | none
  2. otherwise the first usable key among OPENAI_API_KEY, GROQ_API_KEY, GEMINI_API_KEY,
     OPENROUTER_API_KEY, DEEPSEEK_API_KEY, MISTRAL_API_KEY, TOGETHER_API_KEY, or
     PRESIDENT_LLM_API_URL + PRESIDENT_LLM_API_KEY ("custom": any OpenAI-compatible API)
  3. otherwise PRESIDENT_LLM_URL (Ollama)
PRESIDENT_LLM_MODEL overrides the model name for whichever provider is used.
Online providers use the OpenAI-compatible POST {base}/chat/completions.
Only public headlines are sent; never credentials or private data.
"""
import json
import os
import re
import time

import requests

# name: (key variable, base URL, default model). Defaults can be overridden by PRESIDENT_LLM_MODEL.
ONLINE = {
    "openai": ("OPENAI_API_KEY", "https://api.openai.com/v1", "gpt-4o-mini"),
    "groq": ("GROQ_API_KEY", "https://api.groq.com/openai/v1", "llama-3.1-8b-instant"),
    "gemini": ("GEMINI_API_KEY", "https://generativelanguage.googleapis.com/v1beta/openai", "gemini-2.0-flash"),
    "openrouter": ("OPENROUTER_API_KEY", "https://openrouter.ai/api/v1", "openai/gpt-4o-mini"),
    "deepseek": ("DEEPSEEK_API_KEY", "https://api.deepseek.com/v1", "deepseek-chat"),
    "mistral": ("MISTRAL_API_KEY", "https://api.mistral.ai/v1", "mistral-small-latest"),
    "together": ("TOGETHER_API_KEY", "https://api.together.xyz/v1", "meta-llama/Llama-3.3-70B-Instruct-Turbo"),
}


class LLMUnavailable(Exception):
    pass


def _usable(value):
    value = (value or "").strip()
    if not value or value.lower().startswith(("your_", "your-", "<", "changeme")):
        return ""
    return value


def provider():
    """Return dict(name, kind, base, key, model) or None when no model is configured."""
    override = os.getenv("PRESIDENT_LLM_MODEL", "").strip()
    chosen = os.getenv("PRESIDENT_LLM_PROVIDER", "").strip().lower()
    if chosen == "none":
        return None
    custom_url = os.getenv("PRESIDENT_LLM_API_URL", "").strip().rstrip("/")
    custom_key = _usable(os.getenv("PRESIDENT_LLM_API_KEY"))
    ollama_url = os.getenv("PRESIDENT_LLM_URL", "").strip().rstrip("/")

    def online(name):
        var, base, model = ONLINE[name]
        key = _usable(os.getenv(var))
        return {"name": name, "kind": "online", "base": base, "key": key, "model": override or model} if key else None

    if chosen in ONLINE:
        return online(chosen)
    if chosen == "custom":
        return {"name": "custom", "kind": "online", "base": custom_url, "key": custom_key,
                "model": override or "gpt-4o-mini"} if custom_url else None
    if chosen == "ollama":
        return {"name": "ollama", "kind": "ollama", "base": ollama_url, "key": "",
                "model": override or "gemma3:12b"} if ollama_url else None
    if custom_url and custom_key:
        return {"name": "custom", "kind": "online", "base": custom_url, "key": custom_key, "model": override or "gpt-4o-mini"}
    for name in ONLINE:
        found = online(name)
        if found:
            return found
    if ollama_url:
        return {"name": "ollama", "kind": "ollama", "base": ollama_url, "key": "", "model": override or "gemma3:12b"}
    return None


# Reachability, cached so a dead endpoint costs one quick probe per minute.
_status = {"reachable": None, "checked_at": 0.0, "last_ok": None, "error": None, "provider": None}


def status(max_age_s=60, probe_timeout=6):
    """{enabled, provider, model, reachable, last_ok, error}. Probes the provider when stale."""
    p = provider()
    if p is None:
        return {"enabled": False, "provider": "none", "model": None, "reachable": False,
                "last_ok": None, "error": "no model configured", "checked_at": None}
    now = time.time()
    if _status.get("provider") != (p["name"], p["model"]):
        _status.update(reachable=None, checked_at=0.0, error=None, provider=(p["name"], p["model"]))
    if now - _status["checked_at"] > max_age_s:
        try:
            if p["kind"] == "ollama":
                requests.get(f"{p['base']}/api/tags", timeout=probe_timeout).raise_for_status()
            else:
                requests.get(f"{p['base']}/models", timeout=probe_timeout,
                             headers={"Authorization": f"Bearer {p['key']}"}).raise_for_status()
            _status.update(reachable=True, last_ok=now, error=None)
        except requests.HTTPError as error:
            code = getattr(error.response, "status_code", None)
            _status.update(reachable=False, error=f"HTTP {code}" + (" (bad API key?)" if code in (401, 403) else ""))
        except requests.RequestException as error:
            _status.update(reachable=False, error=type(error).__name__)
        _status["checked_at"] = now
    return {"enabled": True, "provider": p["name"], "model": p["model"], "reachable": bool(_status["reachable"]),
            "last_ok": _status["last_ok"], "error": _status["error"], "checked_at": _status["checked_at"]}


def label():
    """Short method label for stored rows, e.g. 'llm:gemma3:12b' or 'llm:groq/llama-3.1-8b-instant'."""
    p = provider()
    if p is None:
        return "llm:none"
    return (f"llm:{p['model']}" if p["kind"] == "ollama" else f"llm:{p['name']}/{p['model']}")[:40]


def _parse_json(text):
    text = (text or "").strip()
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text)
    try:
        return json.loads(text)
    except ValueError:
        match = re.search(r"\{.*\}", text, re.S)
        if match:
            return json.loads(match.group(0))
        raise


def complete_json(prompt, max_tokens=400, temperature=0.0, timeout=60):
    """Send one prompt, return the parsed JSON object. Raises LLMUnavailable."""
    p = provider()
    if p is None:
        raise LLMUnavailable("no model configured")
    try:
        if p["kind"] == "ollama":
            response = requests.post(f"{p['base']}/api/generate", timeout=(5, timeout), json={
                "model": p["model"], "prompt": prompt, "stream": False, "format": "json",
                "options": {"temperature": temperature, "num_predict": max_tokens},
            })
            response.raise_for_status()
            return _parse_json(response.json().get("response") or "{}")
        body = {"model": p["model"], "messages": [{"role": "user", "content": prompt}],
                "temperature": temperature, "max_tokens": max_tokens,
                "response_format": {"type": "json_object"}}
        headers = {"Authorization": f"Bearer {p['key']}", "Content-Type": "application/json"}
        response = requests.post(f"{p['base']}/chat/completions", json=body, headers=headers, timeout=(5, timeout))
        if response.status_code == 400:  # some models reject response_format: retry without it
            body.pop("response_format")
            response = requests.post(f"{p['base']}/chat/completions", json=body, headers=headers, timeout=(5, timeout))
        if response.status_code == 429:
            raise LLMUnavailable("rate limited by the provider")
        response.raise_for_status()
        return _parse_json(response.json()["choices"][0]["message"]["content"])
    except requests.ConnectionError as error:
        _status.update(reachable=False, checked_at=time.time(), error="ConnectionError")
        raise LLMUnavailable(f"{p['name']} unreachable") from error
    except LLMUnavailable:
        raise
    except (requests.RequestException, ValueError, KeyError, IndexError, TypeError) as error:
        raise LLMUnavailable(f"{p['name']}: {error}"[:200]) from error
