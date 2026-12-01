"""Draft response material for a critical theme, written by the local LLM.

Drafts are suggestions for the office's own official accounts. They are never posted by the
system, and every draft must be reviewed by a person. The prompt requires factual, respectful
replies grounded only in the supplied headlines, with no invented facts or numbers and no
attacks on individuals; it also asks the model to list the facts to verify before posting.
"""
import json
import os

import requests

PROMPT = """You help the official communications team of {office} prepare a factual public response.

Critical or mocking public coverage on the theme "{theme}" (real headlines, newest first):
{headlines}

Write response material for the office's OWN official accounts. Rules:
- Factual and respectful. Use only facts in the headlines above or well-known public facts; never invent numbers, quotes or events.
- Address the issue, not people: no insults, no attacks on critics, journalists or parties.
- If a claim cannot be answered from known facts, say what should be checked instead of guessing.
- Drafts are reviewed by a person before posting.

Return JSON only, with these keys:
{{"summary": "<what the critical coverage says, 1-2 sentences>",
 "facts_to_verify": ["<fact the team must confirm before posting>", ...],
 "response_angles": ["<short factual angle>", ...],
 "hooks": ["<opening line, max 15 words>", ...],
 "posts": [{{"platform": "X", "lang": "en", "text": "<max 260 chars>"}},
           {{"platform": "X", "lang": "ur", "text": "<Urdu, max 260 chars>"}},
           {{"platform": "Facebook", "lang": "en", "text": "<2-4 sentences>"}}],
 "hashtags": ["#...", ...],
 "keywords": ["...", ...]}}"""

KEYS = ("summary", "facts_to_verify", "response_angles", "hooks", "posts", "hashtags", "keywords")


def config():
    """(endpoint, model) of the configured model, online or local; ("", None) when none."""
    from . import llm
    p = llm.provider()
    return (p["base"], p["model"]) if p else ("", None)


class DraftUnavailable(Exception):
    pass


def _clean(data):
    out = {"summary": str(data.get("summary") or "")[:600]}
    for key in ("facts_to_verify", "response_angles", "hooks", "hashtags", "keywords"):
        out[key] = [str(x)[:300] for x in (data.get(key) or []) if str(x).strip()][:8]
    out["hashtags"] = [h if h.startswith("#") else f"#{h}" for h in (t.replace(" ", "") for t in out["hashtags"])]
    posts = []
    for post in data.get("posts") or []:
        if isinstance(post, dict) and str(post.get("text") or "").strip():
            posts.append({"platform": str(post.get("platform") or "")[:20], "lang": str(post.get("lang") or "")[:5],
                          "text": str(post["text"])[:1200]})
    out["posts"] = posts[:6]
    return out


def generate(office, theme, headlines, timeout=180):
    """Return cleaned draft material from the configured model, or raise DraftUnavailable."""
    from . import llm
    url, model = config()
    if not url:
        raise DraftUnavailable("No model configured.")
    if not headlines:
        raise DraftUnavailable("No critical items for this theme.")
    prompt = PROMPT.format(office=office, theme=theme,
                           headlines="\n".join(f"- {h[:220]}" for h in headlines[:15]))
    try:
        data = llm.complete_json(prompt, max_tokens=1400, temperature=0.4, timeout=timeout)
    except llm.LLMUnavailable as error:
        raise DraftUnavailable(f"Model did not answer: {error}"[:200]) from error
    if not isinstance(data, dict) or not any(data.get(k) for k in KEYS):
        raise DraftUnavailable("Model returned no usable draft.")
    return {**_clean(data), "model": llm.label().removeprefix("llm:")}


# ---------------------------------------------------------------- no-model drafts

def _n(count, word):
    """'1 item', '2 items'."""
    return f"{count} {word}{'' if count == 1 else 's'}"


def _hashtag(text):
    words = [w for w in str(text).replace("#", " ").split() if w]
    if not words:
        return ""
    if any(ch.isascii() and ch.isalpha() for ch in "".join(words)):
        return "#" + "".join(w[:1].upper() + w[1:] for w in words)
    return "#" + "_".join(words)


def template_draft(office, theme, items, tag_phrases=(), keywords=()):
    """Response material built only from the real items, with bracketed blanks for people to fill.

    No AI model is used and nothing is invented: facts_to_verify are the actual headlines, the
    summary is counts, and every claim slot in hooks and posts is an explicit [placeholder].
    """
    if not items:
        raise DraftUnavailable("No critical items for this theme.")
    sources = []
    for item in items:
        if item.domain_or_account and item.domain_or_account not in sources:
            sources.append(item.domain_or_account)
    tones = {"criticism": 0, "mockery": 0}
    for item in items:
        if item.tone in tones:
            tones[item.tone] += 1
    against = sum(1 for i in items if i.stance == "against")
    summary = (f"{_n(len(items), 'critical item')} about “{theme}” from {_n(len(sources), 'source')}"
               f" ({', '.join(sources[:3])}{'...' if len(sources) > 3 else ''}): {tones['criticism']} criticism,"
               f" {tones['mockery']} mockery, {against} with an against stance.")
    facts = [f"“{i.title_raw[:160]}” ({i.domain_or_account or i.source_name}): confirm what is accurate before replying."
             for i in items[:5]]
    angles = ["Lead with one verifiable fact and its source, and link the official statement."]
    if tones["criticism"] or against:
        angles.append("Answer the specific claim made in the coverage; do not restate the accusation in full.")
    if tones["mockery"]:
        angles.append("Do not repeat or amplify the joke: reply with the factual position only, or not at all.")
    angles += ["If a claim cannot be answered from the record, say what is being checked and when an update will follow.",
               "Keep it about the issue: no comments on critics, journalists or parties."]
    hooks = [f"The facts on {theme}, with sources.",
             f"What the record shows about {theme}.",
             f"{len(items)} reports raised {theme}. Here is the verified position."]
    posts = [
        {"platform": "X", "lang": "en",
         "text": f"On {theme}: [one verified fact, with date]. The office's position: [position]. Full statement: [official link]"},
        {"platform": "X", "lang": "ur",
         "text": f"{theme} کے بارے میں حقائق: [تصدیق شدہ حقیقت]۔ سرکاری مؤقف: [مؤقف]۔ تفصیل: [سرکاری بیان کا لنک]"},
        {"platform": "Facebook", "lang": "en",
         "text": (f"There has been public discussion about {theme}. Here is what the record shows: [verified fact 1]. "
                  f"[verified fact 2]. The office of the {office} [position]. The full statement is here: [official link].")},
    ]
    hashtags = []
    for tag in [*tag_phrases, theme]:
        h = _hashtag(tag)
        if h and h not in hashtags:
            hashtags.append(h)
    return {"summary": summary, "facts_to_verify": facts, "response_angles": angles, "hooks": hooks,
            "posts": posts, "hashtags": hashtags[:8], "keywords": list(keywords)[:8],
            "model": "built-in template", "method": "template_v1"}
