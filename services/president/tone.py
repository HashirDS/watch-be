"""Tone of a matched item toward the office-holder: mockery / criticism / praise / neutral.

Works with NO AI model. Every label is stored with its method and reason, so it is auditable:
  * rules_v1 (always on, no network): mockery cues (config/mockery_cues.yml) give "mockery";
    otherwise criticism / praise cues (config/tone_cues.*.yml plus the stance cue lists) are
    scored by the stance scorer, so the office-holder's own actions, negations and distancing
    are handled the same way as for stance; no cue gives "neutral".
  * Optional refinement: if PRESIDENT_LLM_URL points at a reachable Ollama, items labelled by
    rules are re-read by that model (method "llm:<model>"). If it is off or unreachable nothing
    waits for it and the rule labels stand.
Tone is separate from stance (operator cue lists) and sentiment (headline polarity).
"""
import json
import os
import time
from pathlib import Path

import requests
import yaml

from database.db import db
from database.models import WatchItem

from .text import find_phrase, normalise

CONFIG_DIR = Path(os.getenv("PRESIDENT_CONFIG_DIR") or Path(__file__).resolve().parents[2] / "config")
LABELS = ("mockery", "criticism", "praise", "neutral")
CUE_METHOD = "mockery_cues_v1"
RULES_METHOD = "rules_v1"
RULES_CHECKED = "rules_v1:llm-unclear"  # model answered without a usable label; keep the rule label

PROMPT = """Classify how this public post or headline treats {subject}, whom it mentions.
Labels:
- mockery: jokes, memes, trolling, ridicule, sarcasm or satire aimed at them
- criticism: serious criticism, accusations or opposition, without ridicule
- praise: approval or support for them
- neutral: plain reporting of what they did or said, or they are not the subject
Answer with JSON only: {{"label": "<one label>", "reason": "<max 12 words>"}}
Text: {text}"""


def llm_config():
    """(endpoint, model) of the configured model, online or local; ("", None) when none."""
    from . import llm
    p = llm.provider()
    return (p["base"], p["model"]) if p else ("", None)


def load_cues():
    path = CONFIG_DIR / "mockery_cues.yml"
    data = yaml.safe_load(path.read_text(encoding="utf-8")) if path.exists() else {}
    return [str(c) for c in (data or {}).get("cues") or [] if str(c).strip()]


def mockery_cues(title):
    """Cues from the operator list found in title (whole words; emoji as substrings)."""
    norm = normalise(title)
    found = []
    for cue in load_cues():
        if any(ch.isalnum() for ch in cue):
            if find_phrase(norm, normalise(cue)):
                found.append(cue)
        elif cue in (title or ""):
            found.append(cue)
    return found


from . import llm as _llm

_status = _llm._status  # shared reachability cache (tests reset it)


def model_status():
    """Reachability of the configured model (online provider or Ollama); see llm.status()."""
    st = _llm.status()
    return {**st, "url": llm_config()[0]}


def ask_llm(text, subject, timeout=60):
    """Return (label, reason) from the configured model, or None when there is none or it fails."""
    if not llm_config()[0]:
        return None
    try:
        answer = _llm.complete_json(PROMPT.format(subject=subject, text=text[:600]), max_tokens=120, timeout=timeout)
    except _llm.LLMUnavailable:
        return None
    label = str(answer.get("label") or "").strip().lower() if isinstance(answer, dict) else ""
    if label not in LABELS:
        return None
    return label, str(answer.get("reason") or "")[:200]


def _read_tone_cues(lang):
    path = CONFIG_DIR / f"tone_cues.{lang}.yml"
    return (yaml.safe_load(path.read_text(encoding="utf-8")) or {}) if path.exists() else {}


def tone_lexicon(item_lang):
    """Stance settings and cues, widened with the tone cue lists (praise = support side)."""
    from .stance import _norm_list, load_lexicon

    lex = load_lexicon(item_lang)
    for lang in lex.langs:
        data = _read_tone_cues(lang)
        lex.support += [c for c in _norm_list(data.get("praise")) if c not in lex.support]
        lex.against += [c for c in _norm_list(data.get("criticism")) if c not in lex.against]
    return lex


def rules_tone(item):
    """(label, reason) from the cue lists only. Always returns a label."""
    from .stance import score

    cues = mockery_cues(item.title_raw)
    if cues:
        return "mockery", f"mockery cue: {cues[0]}"
    evidence = item.title_norm or normalise(item.title_raw or "")
    result = score(evidence, normalise(item.matched_phrase_text or ""), tone_lexicon(item.lang))
    fired = [c.split(":", 1)[1] for c in result.cues if ":" in c]
    if result.stance == "against":
        return "criticism", f"criticism cue: {', '.join(fired[:3])}"
    if result.stance == "support":
        return "praise", f"praise cue: {', '.join(fired[:3])}"
    if "subject-agent" in result.cues:
        return "neutral", "the office-holder is the one acting"
    return "neutral", "no tone cue" if not fired else f"mixed cues: {', '.join(fired[:3])}"


def classify_item(item, subject, use_llm=True):
    """Label one item. Rules always decide; a reachable model may refine. Returns True."""
    cues = mockery_cues(item.title_raw)
    item.mockery_cues = ", ".join(cues)[:200] or ""
    result = ask_llm(item.title_raw, subject) if use_llm else None
    if result:
        item.tone, item.tone_reason = result
        item.tone_method = _llm.label()
        return True
    if item.tone and item.tone_method == RULES_METHOD and use_llm:
        item.tone_method = RULES_CHECKED  # model gave no usable label; do not ask again
        return True
    label, reason = rules_tone(item)
    item.tone, item.tone_method, item.tone_reason = label, CUE_METHOD if label == "mockery" and cues else RULES_METHOD, reason[:200]
    return True


def pending_count():
    """Items still waiting for any label (rules label new items within one worker pass)."""
    return WatchItem.query.filter(WatchItem.tone.is_(None)).count()


def refine_count():
    """Rule-labelled items an optional model could still re-read."""
    return WatchItem.query.filter(WatchItem.tone_method == RULES_METHOD).count()


def classify_pending(limit=200, budget_s=120, refine_limit=25):
    """Label every unlabelled item by rules; then, if a model is reachable, refine some.

    Rules are instant, so all new items get a tone each pass without any model. The model pass
    is optional and bounded by the time budget.
    """
    from .profile import active_profile

    profile = active_profile()
    subject = profile.office_title if profile else "the office-holder"
    new_rows = WatchItem.query.filter(WatchItem.tone.is_(None)).order_by(WatchItem.first_seen_at.desc()).limit(limit).all()
    for row in new_rows:
        classify_item(row, subject, use_llm=False)
    db.session.commit()
    refined, use_llm = 0, bool(llm_config()[0]) and bool(model_status()["reachable"])
    if use_llm:
        started = time.monotonic()
        rows = (WatchItem.query.filter(WatchItem.tone_method == RULES_METHOD)
                .order_by(WatchItem.first_seen_at.desc()).limit(refine_limit).all())
        for row in rows:
            if time.monotonic() - started > budget_s or not _status["reachable"]:
                break
            classify_item(row, subject, use_llm=True)
            refined += row.tone_method.startswith("llm:")
            db.session.commit()
    return {"checked": len(new_rows), "decided": len(new_rows), "refined": refined, "llm": use_llm}


def run_tone_worker(app, every_s=None):
    """Background loop. Never blocks the collectors (separate thread).

    Works through a backlog quickly (short pause) while the model answers, and falls back to the
    normal interval when there is nothing left or the model is unreachable.
    """
    every_s = every_s or int(os.getenv("PRESIDENT_TONE_EVERY_S", "30"))
    print(f"🏛️ [President] Tone worker active (LLM: {llm_config()[0] or 'off'}).")
    while True:
        pause = every_s
        try:
            with app.app_context():
                result = classify_pending()
                if pending_count() or (result["llm"] and refine_count()):
                    pause = 2
        except Exception as error:  # noqa: BLE001
            with app.app_context():
                db.session.rollback()
            print(f"⚠️ [President] tone: {error}")
        time.sleep(pause)
