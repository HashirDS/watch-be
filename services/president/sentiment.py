"""Headline sentiment for watch items (positive / negative / neutral). Tone only, not stance.

v2 fixes two faults seen on real watch headlines with the shared scorer (services/sentiment.py,
left unchanged for SocialPost):
  1. Its fallback matched word-list entries as substrings, so a short entry could fire inside an
     unrelated longer word. Here every entry is a whole-phrase match after normalisation.
  2. Its TextBlob fallback labelled objective news words as opinion ("foreign" -0.12, "first" +0.25,
     "new" +0.14), turning plain diplomatic headlines negative or positive. Here TextBlob only
     decides when the text is clearly opinionated: |polarity| >= 0.3 and subjectivity >= 0.4.
Urdu-script text is scored by the word lists only (TextBlob is English-only).
The word lists are operator-owned: config/sentiment_words.yml, read on every call.
"""
import os
from pathlib import Path

import yaml

from .text import find_phrase, normalise

CONFIG_DIR = Path(os.getenv("PRESIDENT_CONFIG_DIR") or Path(__file__).resolve().parents[2] / "config")

METHOD = "headline_polarity_v2"
MIN_POLARITY = 0.3
MIN_SUBJECTIVITY = 0.4

def _word_lists():
    path = CONFIG_DIR / "sentiment_words.yml"
    data = yaml.safe_load(path.read_text(encoding="utf-8")) if path.exists() else {}
    data = data or {}
    return {
        key: sorted({normalise(w) for w in data.get(key) or [] if normalise(w)})
        for key in ("negative", "positive")
    }


def _has_urdu(text):
    return any("؀" <= ch <= "ۿ" for ch in text)


def score(title):
    """Return (label, reason)."""
    norm = normalise(title)
    if not norm:
        return "neutral", "empty"
    lists = _word_lists()
    neg = [w for w in lists["negative"] if find_phrase(norm, w)]
    pos = [w for w in lists["positive"] if find_phrase(norm, w)]
    if len(pos) > len(neg):
        return "positive", f"words: {', '.join(pos)}"
    if len(neg) > len(pos):
        return "negative", f"words: {', '.join(neg)}"
    if neg or pos:
        return "neutral", "word lists tie"
    latin = "".join(ch for ch in str(title) if not ("؀" <= ch <= "ۿ"))
    if not latin.strip() or (_has_urdu(title) and len(latin.split()) < 3):
        return "neutral", "no cue (Urdu: word lists only)"
    from textblob import TextBlob

    blob = TextBlob(latin)
    polarity, subjectivity = blob.sentiment.polarity, blob.sentiment.subjectivity
    if abs(polarity) >= MIN_POLARITY and subjectivity >= MIN_SUBJECTIVITY:
        return ("positive" if polarity > 0 else "negative"), f"textblob {polarity:+.2f}/{subjectivity:.2f}"
    return "neutral", f"textblob below threshold {polarity:+.2f}/{subjectivity:.2f}"


def headline_sentiment(title):
    return score(title)[0]
