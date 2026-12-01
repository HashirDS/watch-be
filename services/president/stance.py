"""Stage 4: stance toward the watched office, from the operator's cue lexicon.

Writes only WatchItem.stance / stance_confidence / stance_method. SocialPost.sentiment
(the national headline polarity) is never read or written here. Neutral is the default.
"""
import os
import re
from dataclasses import dataclass, field
from pathlib import Path

import yaml

from .text import find_phrase, normalise

CONFIG_DIR = Path(os.getenv("PRESIDENT_CONFIG_DIR") or Path(__file__).resolve().parents[2] / "config")
METHOD = "lexicon_v1"
_TOKEN = re.compile(r"\w+(?:'\w+)?", re.UNICODE)
_SENTENCE = re.compile(r"(?<=[.!?۔؟])\s+|\n+")


@dataclass
class Lexicon:
    langs: tuple
    threshold: float = 0.5
    negation_window: int = 3
    negation_scope: str = "before"
    subject_guard_window: int = 3
    support: list = field(default_factory=list)
    against: list = field(default_factory=list)
    negation: set = field(default_factory=set)
    distancing: list = field(default_factory=list)
    agent_markers: set = field(default_factory=set)


@dataclass(frozen=True)
class StanceResult:
    stance: str
    confidence: float
    method: str
    cues: tuple = ()


def _read(lang):
    path = CONFIG_DIR / f"stance_cues.{lang}.yml"
    if not path.exists():
        return {}
    return yaml.safe_load(path.read_text(encoding="utf-8")) or {}


def _norm_list(values):
    seen = []
    for value in values or []:
        norm = normalise(value)
        if norm and norm not in seen:
            seen.append(norm)
    return seen


def load_lexicon(item_lang):
    """Urdu-script items use the ur file; Latin-script items use en + roman together."""
    langs = ("ur",) if item_lang == "ur" else ("en", "roman")
    files = [_read(lang) for lang in langs]
    lex = Lexicon(langs=langs)
    if not any(files):
        return lex
    # Several files: take the strictest threshold and the widest windows and scopes.
    lex.threshold = max(float(f.get("threshold", 0.5)) for f in files if f)
    lex.negation_window = max(int(f.get("negation_window", 3)) for f in files if f)
    lex.subject_guard_window = max(int(f.get("subject_guard_window", 3)) for f in files if f)
    scopes = {str(f.get("negation_scope", "before")) for f in files if f}
    lex.negation_scope = "both" if len(scopes) > 1 or "both" in scopes else scopes.pop()
    for f in files:
        lex.support += _norm_list(f.get("support"))
        lex.against += _norm_list(f.get("against"))
        lex.distancing += _norm_list(f.get("distancing"))
        lex.negation |= set(_norm_list(f.get("negation")))
        lex.agent_markers |= set(_norm_list(f.get("agent_markers")))
    return lex


def evidence_text(title_norm, body_norm, matched_field, phrase_norm):
    """The text stance is read from: the title, or the body sentences holding the phrase."""
    if matched_field == "title" or not body_norm:
        return title_norm
    sentences = [s for s in _SENTENCE.split(body_norm) if find_phrase(s, phrase_norm)]
    return " ".join(sentences) or title_norm


def _token_spans(text):
    return [(m.start(), m.end(), m.group(0)) for m in _TOKEN.finditer(text)]


def _occurrences(text, needle):
    """Start offsets of whole-phrase occurrences of needle in text."""
    found = []
    start = text.find(needle)
    while start != -1:
        if find_phrase(text[max(0, start - 1): start + len(needle) + 1], needle):
            found.append(start)
        start = text.find(needle, start + 1)
    return found


def _token_index(spans, offset):
    for index, (start, end, _) in enumerate(spans):
        if start <= offset < end or offset < start:
            return index
    return len(spans) - 1


def score(evidence, phrase_norm, lex):
    """Return StanceResult for normalised evidence text and the matched phrase."""
    if not evidence or not (lex.support or lex.against):
        return StanceResult("neutral", 0.0, METHOD)
    spans = _token_spans(evidence)
    words = [w for _, _, w in spans]
    phrase_ends = []
    agent = False
    for start in _occurrences(evidence, phrase_norm):
        end_index = _token_index(spans, start + len(phrase_norm) - 1)
        phrase_ends.append(end_index)
        if end_index + 1 < len(words) and words[end_index + 1] in lex.agent_markers:
            agent = True  # Urdu/roman: the office-holder is the grammatical agent
    if agent:
        return StanceResult("neutral", 0.0, METHOD, ("subject-agent",))
    distanced = any(_occurrences(evidence, marker) for marker in lex.distancing)
    weight = 0.5 if distanced else 1.0
    totals = {"support": 0.0, "against": 0.0}
    used = []
    for side in ("support", "against"):
        for cue in getattr(lex, side):
            for start in _occurrences(evidence, cue):
                first = _token_index(spans, start)
                last = _token_index(spans, start + len(cue) - 1)
                if any(end < first <= end + lex.subject_guard_window for end in phrase_ends):
                    continue  # the office-holder's own action, not a judgement of them
                before = words[max(0, first - lex.negation_window): first]
                after = words[last + 1: last + 1 + lex.negation_window]
                window = []
                if lex.negation_scope in ("before", "both"):
                    window += before
                if lex.negation_scope in ("after", "both"):
                    window += after
                if any(word in lex.negation for word in window):
                    continue
                totals[side] += weight
                used.append(f"{side}:{cue}")
    support, against = totals["support"], totals["against"]
    confidence = round(abs(support - against) / (support + against + 1.0), 3)
    if confidence < lex.threshold or support == against:
        return StanceResult("neutral", confidence, METHOD, tuple(used))
    return StanceResult("support" if support > against else "against", confidence, METHOD, tuple(used))


def stance_for(title_norm, body_norm, matched_field, phrase_norm, item_lang):
    lex = load_lexicon(item_lang)
    evidence = evidence_text(title_norm, body_norm, matched_field, phrase_norm)
    result = score(evidence, phrase_norm, lex)
    return StanceResult(result.stance, result.confidence, f"{METHOD}:{'+'.join(lex.langs)}", result.cues)
