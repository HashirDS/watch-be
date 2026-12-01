"""Stage 5 (keyword windows, trending) and Stage 6 (narrative clusters).

Everything here reads matched WatchItem rows only. Nothing is padded: too little volume
returns low_volume, fewer than five qualifying clusters returns fewer.
"""
import math
import os
import re
from collections import Counter, defaultdict
from datetime import datetime, timedelta
from pathlib import Path

import yaml

from database.db import db
from database.models import WatchCluster, WatchItem, WatchKeywordWindow

from .profile import active_profile, concept_index
from .text import ARABIC_LETTER, normalise

CONFIG_DIR = Path(os.getenv("PRESIDENT_CONFIG_DIR") or Path(__file__).resolve().parents[2] / "config")
WINDOW = timedelta(minutes=60)
_TOKEN = re.compile(f"[{ARABIC_LETTER}]+|[a-z0-9]+(?:'[a-z]+)?")
_FUTURE_SLACK = timedelta(minutes=10)


def env_float(name, default):
    try:
        return float(os.getenv(name, default))
    except (TypeError, ValueError):
        return float(default)


ALPHA = env_float("PRESIDENT_TREND_ALPHA", 3)
MIN_COUNT = int(env_float("PRESIDENT_TREND_MIN_COUNT", 5))
MIN_SOURCES = int(env_float("PRESIDENT_TREND_MIN_SOURCES", 3))
RISING_RATIO = env_float("PRESIDENT_TREND_RISING_RATIO", 1.5)
CLUSTER_MIN_DOMAINS = int(env_float("PRESIDENT_CLUSTER_MIN_DOMAINS", 3))
CLUSTER_SIMILARITY = env_float("PRESIDENT_CLUSTER_SIMILARITY", 0.3)
RECOMPUTE_WINDOWS = int(env_float("PRESIDENT_RECOMPUTE_WINDOWS", 48))


# ------------------------------------------------------------------ time basis

def event_time(item):
    """published_at when known and not in the future, otherwise first_seen_at.

    Radio Pakistan items have no time (date only), so they always use first_seen_at.
    """
    if item.published_at and item.published_at <= item.first_seen_at + _FUTURE_SLACK:
        return item.published_at
    return item.first_seen_at


def time_basis(item):
    usable = item.published_at and item.published_at <= item.first_seen_at + _FUTURE_SLACK
    return "published_at" if usable else "first_seen_at"


def floor_hour(moment):
    return moment.replace(minute=0, second=0, microsecond=0)


# ------------------------------------------------------------------ tokenising

def load_stopwords():
    words = {}
    for lang in ("en", "ur", "roman"):
        path = CONFIG_DIR / f"stopwords.{lang}.yml"
        data = yaml.safe_load(path.read_text(encoding="utf-8")) if path.exists() else {}
        words[lang] = {normalise(word) for word in (data or {}).get("words") or [] if normalise(word)}
    return {"latin": words["en"] | words["roman"], "ur": words["ur"]}


def profile_tokens(profile):
    """Profile phrases and their component tokens: present in every item, so never a keyword."""
    blocked = set()
    for phrase in getattr(profile, "phrases", ()) or ():
        tokens = [t[:-2] if t.endswith("'s") else t for t in _TOKEN.findall(phrase.phrase_norm)]
        blocked.update(tokens)
        blocked.add(" ".join(tokens))
    return blocked


def is_urdu(token):
    return not token[0].isascii()


def terms_for(text_norm, stopwords, blocked):
    """Unigrams and bigrams. Arabic-script and ASCII runs are separate tokens; no stemming.

    A bigram is two adjacent kept tokens of the same script with nothing dropped between.
    """
    # "huang's" -> "huang": a possessive must not hide a profile token or split a term.
    tokens = [t[:-2] if t.endswith("'s") else t for t in _TOKEN.findall(text_norm)]
    kept = []
    for token in tokens:
        urdu = is_urdu(token)
        stop = stopwords["ur"] if urdu else stopwords["latin"]
        drop = (
            token in stop or token in blocked or token.isdigit()
            or (not urdu and len(token) < 3) or (urdu and len(token) < 2)
        )
        kept.append(None if drop else token)
    unigrams = {token for token in kept if token}
    bigrams = set()
    for left, right in zip(kept, kept[1:]):
        if left and right and is_urdu(left) == is_urdu(right):
            pair = f"{left} {right}"
            if pair not in blocked:
                bigrams.add(pair)
    return unigrams | bigrams


def term_script(term, item_lang):
    if is_urdu(term):
        return "ur"
    return "roman" if item_lang == "roman" else "en"


# ------------------------------------------------------------------ Stage 5: windows

def count_window(items, stopwords, blocked, concepts):
    """{term_norm: {term, script, count, sources:set, concept_id}} for one window's items."""
    found = {}
    for item in items:
        for term in terms_for(item.title_norm, stopwords, blocked):
            slot = found.setdefault(term, {
                "term": term, "script": term_script(term, item.lang), "count": 0,
                "sources": set(), "concept_id": concepts.get(term),
            })
            slot["count"] += 1
            slot["sources"].add(item.domain_or_account)
    return found


def refresh_keyword_windows(now=None, windows=None):
    """Recompute and store the last N closed 60-minute windows (late items land correctly).

    Older windows are left as stored, so the series stays reconstructible.
    """
    now = now or datetime.utcnow()
    windows = RECOMPUTE_WINDOWS if windows is None else windows
    current_start = floor_hour(now)  # the open window; not stored until it closes
    first_start = current_start - WINDOW * windows
    profile = active_profile()
    stopwords = load_stopwords()
    blocked = profile_tokens(profile)
    concepts = concept_index()
    pool = WatchItem.query.filter(WatchItem.first_seen_at >= first_start - timedelta(days=2)).all()
    by_window = defaultdict(list)
    for item in pool:
        start = floor_hour(event_time(item))
        if first_start <= start < current_start:
            by_window[start].append(item)
    WatchKeywordWindow.query.filter(
        WatchKeywordWindow.window_start >= first_start, WatchKeywordWindow.window_start < current_start,
    ).delete(synchronize_session=False)
    stored = 0
    for start, items in by_window.items():
        for slot in count_window(items, stopwords, blocked, concepts).values():
            db.session.add(WatchKeywordWindow(
                window_start=start, window_end=start + WINDOW, term=slot["term"][:160],
                term_norm=slot["term"][:160], script=slot["script"], count=slot["count"],
                distinct_sources=len(slot["sources"]), concept_id=slot["concept_id"],
            ))
            stored += 1
    db.session.commit()
    return stored


def direction(cur, prev, alpha=None):
    alpha = ALPHA if alpha is None else alpha
    score = (cur + alpha) / (prev + alpha)
    if prev == 0 and cur > 0:
        return "new", score
    if score >= RISING_RATIO:
        return "rising", score
    if score <= 1 / RISING_RATIO:
        return "falling", score
    return "steady", score


def trending(rows_cur, rows_prev, window_items, alpha=None, min_count=None, min_sources=None):
    """Score = (c_cur + α) / (c_prev + α). Gates: c ≥ min_count and ≥ min_sources sources.

    A falling term is listed when it passed the gates in the previous window.
    Returns (terms, low_volume).
    """
    min_count = MIN_COUNT if min_count is None else min_count
    min_sources = MIN_SOURCES if min_sources is None else min_sources
    if window_items < min_count:
        return [], True
    cur = {row.term_norm: row for row in rows_cur}
    prev = {row.term_norm: row for row in rows_prev}
    terms = []
    for term in set(cur) | set(prev):
        c, p = cur.get(term), prev.get(term)
        c_count, p_count = (c.count if c else 0), (p.count if p else 0)
        passes_now = c is not None and c_count >= min_count and c.distinct_sources >= min_sources
        passed_before = p is not None and p_count >= min_count and p.distinct_sources >= min_sources
        if not passes_now and not passed_before:
            continue
        label, score = direction(c_count, p_count, alpha)
        if not passes_now and label != "falling":
            continue
        ref = c or p
        terms.append({
            "term": ref.term, "term_norm": term, "script": ref.script, "concept_id": ref.concept_id,
            "count": c_count, "prev_count": p_count, "score": round(score, 3), "direction": label,
            "distinct_sources": c.distinct_sources if c else 0,
        })
    order = {"new": 0, "rising": 1, "steady": 2, "falling": 3}
    terms.sort(key=lambda t: (order[t["direction"]], -t["score"], -t["count"], t["term"]))
    return terms, not terms


# ------------------------------------------------------------------ Stage 6: clusters

def background_titles(days=7, limit=5000):
    """Headlines Pulseint already stores (SocialPost), used only as the IDF reference corpus.

    IDF computed over the matched items alone is distorted: they all share the profile's topic,
    so ordinary story words look common and same-story headlines stop resembling each other.
    """
    from database.models import SocialPost

    since = datetime.utcnow() - timedelta(days=days)
    rows = (SocialPost.query.with_entities(SocialPost.text).filter(SocialPost.created_at >= since)
            .order_by(SocialPost.id.desc()).limit(limit).all())
    return [normalise(text) for (text,) in rows if text]


def _vectors(items, stopwords, blocked, concepts, background=()):
    """Unigram TF-IDF. Bigrams make headline vectors too sparse to compare; they label only."""
    def doc_terms(text_norm):
        terms = {t for t in terms_for(text_norm, stopwords, blocked) if " " not in t}
        # Aliases put English, Urdu-script and roman forms of one concept on the same axis.
        return {f"concept:{concepts[t]}" if t in concepts else t for t in terms}

    docs = [doc_terms(item.title_norm) for item in items]
    seen_titles = {item.title_norm for item in items}
    reference = [doc_terms(text) for text in background if text not in seen_titles]
    df = Counter(term for doc in docs + reference for term in doc)
    n = len(docs) + len(reference)
    vectors = []
    for doc in docs:
        weights = {term: math.log((1 + n) / (1 + df[term])) + 1.0 for term in doc}
        norm = math.sqrt(sum(w * w for w in weights.values())) or 1.0
        vectors.append({term: w / norm for term, w in weights.items()})
    return vectors


def _cosine(a, b):
    if len(a) > len(b):
        a, b = b, a
    return sum(weight * b.get(term, 0.0) for term, weight in a.items())


def _centroid(members, vectors):
    total = defaultdict(float)
    for index in members:
        for term, weight in vectors[index].items():
            total[term] += weight
    norm = math.sqrt(sum(w * w for w in total.values())) or 1.0
    return {term: w / norm for term, w in total.items()}


def cluster_items(items, min_domains=None, similarity=None, limit=5, background=None):
    """TF-IDF over matched titles, centroid clustering, then the size and domain gate.

    Returns at most `limit` clusters; fewer if fewer qualify. Never pads.
    """
    min_domains = CLUSTER_MIN_DOMAINS if min_domains is None else min_domains
    similarity = CLUSTER_SIMILARITY if similarity is None else similarity
    if not items:
        return []
    profile = active_profile()
    stopwords = load_stopwords()
    blocked = profile_tokens(profile)
    concepts = concept_index()
    items = sorted(items, key=lambda item: (event_time(item), item.id))
    if background is None:
        background = background_titles()
    vectors = _vectors(items, stopwords, blocked, concepts, background)
    clusters = []  # list of member index lists
    centroids = []
    for index, vector in enumerate(vectors):
        if not vector:
            continue
        best, best_sim = None, 0.0
        for c_index, centroid in enumerate(centroids):
            sim = _cosine(vector, centroid)
            if sim > best_sim:
                best, best_sim = c_index, sim
        if best is not None and best_sim >= similarity:
            clusters[best].append(index)
            centroids[best] = _centroid(clusters[best], vectors)
        else:
            clusters.append([index])
            centroids.append(dict(vector))
    result = []
    for members, centroid in zip(clusters, centroids):
        domains = {items[i].domain_or_account for i in members}
        if len(members) < 3 or len(domains) < min_domains:
            continue
        weights = defaultdict(float)
        surface = {}
        for i in members:
            for term in terms_for(items[i].title_norm, stopwords, blocked):
                key = f"concept:{concepts[term]}" if term in concepts else term
                weights[key] += centroid.get(key, 0.0)
                surface.setdefault(key, term)
        ranked = sorted(weights.items(), key=lambda kv: (-kv[1], -(" " in surface[kv[0]]), surface[kv[0]]))
        top_terms = [surface[key] for key, _ in ranked[:5]]
        label = " · ".join(top_terms[:3])
        member_items = [items[i] for i in members]
        newest_first = sorted(member_items, key=lambda item: event_time(item), reverse=True)
        samples, sample_domains = [], set()
        for item in newest_first:
            if item.domain_or_account not in sample_domains:
                samples.append(item)
                sample_domains.add(item.domain_or_account)
            if len(samples) == 2:
                break
        result.append({
            "label": label, "top_terms": top_terms, "member_count": len(members),
            "distinct_domains": len(domains), "members": member_items, "samples": samples,
        })
    result.sort(key=lambda c: (-c["member_count"], -c["distinct_domains"], c["label"]))
    return result[:limit]


def refresh_clusters(now=None, hours=None):
    """Store the current top clusters as a snapshot and point member items at them."""
    now = now or datetime.utcnow()
    hours = int(env_float("PRESIDENT_NARRATIVE_HOURS", 24)) if hours is None else hours
    start = now - timedelta(hours=hours)
    items = [i for i in WatchItem.query.filter(WatchItem.first_seen_at >= start - timedelta(days=2)).all()
             if start <= event_time(i) <= now]
    clusters = cluster_items(items)
    WatchItem.query.filter(WatchItem.cluster_id.isnot(None)).update({"cluster_id": None})
    for cluster in clusters:
        row = WatchCluster(
            window_start=start, window_end=now, label=cluster["label"][:200], top_terms=cluster["top_terms"],
            member_count=cluster["member_count"], distinct_domains=cluster["distinct_domains"],
        )
        db.session.add(row)
        db.session.flush()
        for item in cluster["members"]:
            item.cluster_id = row.id
    db.session.commit()
    return len(clusters)


def backfill_sentiment(limit=2000):
    """Score items with no sentiment or an older method. Rows already on the current method stay."""
    from .sentiment import METHOD as SENTIMENT_METHOD, headline_sentiment

    rows = (WatchItem.query
            .filter((WatchItem.sentiment.is_(None)) | (WatchItem.sentiment_method != SENTIMENT_METHOD))
            .limit(limit).all())
    for row in rows:
        row.sentiment = headline_sentiment(row.title_raw)
        row.sentiment_method = SENTIMENT_METHOD
    db.session.commit()
    return len(rows)


def backfill_origin_country():
    """Items stored before origin_country existed get their connector's fixed country.

    Per-item sources (GDELT, GNews) keep NULL for old rows: their country was not stored.
    """
    from .runner import connectors

    fixed = {c.name: c.origin_country for c in connectors() if c.origin_country}
    updated = 0
    for name, country in fixed.items():
        updated += (WatchItem.query.filter(WatchItem.source_name == name, WatchItem.origin_country.is_(None))
                    .update({"origin_country": country}, synchronize_session=False))
    db.session.commit()
    return updated


def refresh_analytics(now=None):
    backfill_sentiment()
    backfill_origin_country()
    windows = refresh_keyword_windows(now)
    clusters = refresh_clusters(now)
    return {"keyword_rows": windows, "clusters": clusters}
