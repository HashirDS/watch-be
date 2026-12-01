"""Presidential Watch API (/api/president/*).

Every count here is computed from watch_item rows and can be reproduced with
GET /api/president/items using the same filters (bucket bounds, term, ids, stance, source).
"""
import os
from collections import Counter, defaultdict
from datetime import datetime, timedelta

from flask import Blueprint, g, jsonify, request

from database.db import db
from database.models import WatchFetchLog, WatchItem, WatchProfile
from services.president import analytics
from services.president.connectors.radio import url_date
from services.president.profile import (
    active_profile, save_concepts, save_profile, serialise, serialise_concepts,
)
from services.president.sentiment import METHOD as SENTIMENT_METHOD
from services.president.tone import llm_config as tone_llm_config
from services.president.text import normalise

president_bp = Blueprint("president_bp", __name__)

BUCKETS = {"15m": 15, "30m": 30, "60m": 60}
LOW_CONFIDENCE = float(os.getenv("PRESIDENT_LOW_CONFIDENCE", "0.6"))
PROBLEM_STATUSES = ("throttled", "error")
SENTIMENT_KEY = {"positive": "positive", "negative": "negative", "neutral": "neutral_sentiment"}


def _iso(moment):
    return moment.isoformat() + "Z" if moment else None


def _int_arg(name, default, low, high):
    value = request.args.get(name, default, type=int)
    return max(low, min(value if value is not None else default, high))


def _parse_time(value):
    if not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).replace(tzinfo=None)
    except ValueError:
        return None


def _items_since(start):
    # first_seen_at is indexed; published_at can be earlier than first_seen_at, so look back 2 days.
    return WatchItem.query.filter(WatchItem.first_seen_at >= start - timedelta(days=2)).all()


def _strategic_only():
    if (getattr(g, "auth", None) or {}).get("r") != "strategic":
        return jsonify({"error": "Only strategic users can edit the watch profile"}), 403
    return None


def item_json(item, phrase_lookup=None):
    return {
        "id": item.id,
        "source": item.source_name,
        "url": item.url,
        "title": item.title_raw,
        "lang": item.lang,
        "domain_or_account": item.domain_or_account,
        "published_at": _iso(item.published_at),
        "first_seen_at": _iso(item.first_seen_at),
        "event_time": _iso(analytics.event_time(item)),
        "time_basis": analytics.time_basis(item),
        "url_date": url_date(item.url).isoformat() if url_date(item.url) else None,
        "matched_phrase_id": item.matched_phrase_id,
        "matched_phrase": item.matched_phrase_text,
        "matched_field": item.matched_field,
        "stance": item.stance,
        "stance_confidence": item.stance_confidence,
        "stance_method": item.stance_method,
        "sentiment": item.sentiment,
        "sentiment_method": item.sentiment_method,
        "tone": item.tone,
        "tone_method": item.tone_method,
        "tone_reason": item.tone_reason,
        "mockery_cues": item.mockery_cues or None,
        "is_mockery": is_mockery(item),
        "likes": item.likes, "shares": item.shares, "replies": item.replies, "views": item.views,
        "interactions": interactions(item),
        "metrics_at": _iso(item.metrics_at),
        "origin_country": item.origin_country,
        "origin_group": origin_group(item),
        "cluster_id": item.cluster_id,
    }


TONES = ("mockery", "criticism", "praise", "neutral")
SOCIAL_SOURCES = ("Mastodon tags", "Bluesky search", "YouTube search")


def origin_group(item):
    """pakistan / international / social / unknown, from the outlet's country."""
    if item.source_name in SOCIAL_SOURCES:
        return "social"
    if not item.origin_country:
        return "unknown"
    return "pakistan" if item.origin_country == "Pakistan" else "international"


def interactions(item):
    """likes + shares + replies as reported; None when the platform gave no counts."""
    values = [item.likes, item.shares, item.replies]
    return sum(v for v in values if v is not None) if any(v is not None for v in values) else None


def is_mockery(item):
    """Listed on the satire & mockery page: tone says mockery, or an operator mockery cue fired."""
    return item.tone == "mockery" or bool(item.mockery_cues)


def is_critical(item):
    """Counter-narrative pool: against the office (stance) or critical/mocking in tone."""
    return item.stance == "against" or item.tone in ("criticism", "mockery") or is_mockery(item)


def _tone_split(items):
    counts = Counter(item.tone for item in items)
    out = {key: counts.get(key, 0) for key in TONES}
    out["unclassified"] = counts.get(None, 0)
    return out


# ------------------------------------------------------------------ profile


def _n(count, word):
    """'1 item', '2 items'."""
    return f"{count} {word}{'' if count == 1 else 's'}"


@president_bp.route("/president/profile", methods=["GET"])
def get_profile():
    row = WatchProfile.query.filter_by(active=True).order_by(WatchProfile.id.desc()).first()
    profile = serialise(row)
    return jsonify({
        "configured": bool(profile and profile["phrases"]),
        "profile": profile,
        "concepts": serialise_concepts(),
    })


def _save(profile_id):
    denied = _strategic_only()
    if denied:
        return denied
    payload = request.get_json(silent=True) or {}
    try:
        row = save_profile(payload, profile_id)
        if "concepts" in payload:
            save_concepts(payload["concepts"])
    except LookupError as error:
        db.session.rollback()
        return jsonify({"error": str(error)}), 404
    except (ValueError, AttributeError, TypeError) as error:
        db.session.rollback()
        return jsonify({"error": str(error)}), 400
    return jsonify({"profile": serialise(row), "concepts": serialise_concepts()}), (201 if profile_id is None else 200)


@president_bp.route("/president/profile", methods=["POST"])
def create_profile():
    return _save(None)


@president_bp.route("/president/profile", methods=["PUT"])
def update_profile():
    payload = request.get_json(silent=True) or {}
    profile_id = payload.get("id")
    if profile_id is None:
        current = WatchProfile.query.filter_by(active=True).order_by(WatchProfile.id.desc()).first()
        if current is None:
            return jsonify({"error": "No profile yet: create one with POST"}), 404
        profile_id = current.id
    return _save(int(profile_id))


# ------------------------------------------------------------------ timeseries

@president_bp.route("/president/timeseries", methods=["GET"])
def timeseries():
    hours = _int_arg("hours", 24, 1, 168)
    bucket_name = request.args.get("bucket", "60m")
    if bucket_name not in BUCKETS:
        return jsonify({"error": f"bucket must be one of {', '.join(BUCKETS)}"}), 400
    size = timedelta(minutes=BUCKETS[bucket_name])
    now = datetime.utcnow()
    end = analytics.floor_hour(now) + size * ((now - analytics.floor_hour(now)) // size + 1)
    start = end - timedelta(hours=hours)
    buckets = []
    cursor = start
    while cursor < end:
        buckets.append({
            "start": cursor, "end": cursor + size, "total": 0, "support": 0, "against": 0, "neutral": 0,
            "low_confidence": 0, "by_published_at": 0, "by_first_seen_at": 0,
            "positive": 0, "negative": 0, "neutral_sentiment": 0,
            "throttled": set(), "errored": set(), "ran": set(),
        })
        cursor += size

    def slot(moment):
        if start <= moment < end:
            return buckets[int((moment - start) // size)]
        return None

    totals = Counter()
    window_items = []
    for item in _items_since(start):
        target = slot(analytics.event_time(item))
        if target is None:
            continue
        window_items.append(item)
        target["total"] += 1
        target[item.stance] += 1
        target["by_" + analytics.time_basis(item)] += 1
        sentiment_key = SENTIMENT_KEY.get(item.sentiment)
        if sentiment_key:
            target[sentiment_key] += 1
            totals[sentiment_key] += 1
        totals[item.stance] += 1
        totals["total"] += 1
        if item.stance != "neutral" and item.stance_confidence < LOW_CONFIDENCE:
            target["low_confidence"] += 1
            totals["low_confidence"] += 1
    for log in WatchFetchLog.query.filter(WatchFetchLog.started_at >= start).all():
        target = slot(log.started_at)
        if target is None:
            continue
        if log.status == "throttled":
            target["throttled"].add(log.source_name)
        elif log.status == "error":
            target["errored"].add(log.source_name)
        if log.status != "skipped":
            target["ran"].add(log.source_name)
    profile = active_profile()
    return jsonify({
        "configured": bool(profile and profile.phrases),
        "hours": hours,
        "bucket": bucket_name,
        "time_basis": "published_at when known, else first_seen_at",
        "low_confidence_below": LOW_CONFIDENCE,
        "totals": {key: totals.get(key, 0) for key in ("total", "support", "against", "neutral", "low_confidence")},
        "sentiment_totals": {
            "positive": totals.get("positive", 0), "negative": totals.get("negative", 0),
            "neutral": totals.get("neutral_sentiment", 0),
            "unscored": totals.get("total", 0) - sum(totals.get(k, 0) for k in ("positive", "negative", "neutral_sentiment")),
        },
        "sentiment_method": SENTIMENT_METHOD,
        "tone_totals": _tone_split(window_items),
        "mockery_total": sum(1 for i in window_items if is_mockery(i)),
        "critical_total": sum(1 for i in window_items if is_critical(i)),
        "buckets": [
            {
                "start": _iso(b["start"]), "end": _iso(b["end"]), "partial": b["end"] > now,
                "total": b["total"], "support": b["support"], "against": b["against"], "neutral": b["neutral"],
                "low_confidence": b["low_confidence"],
                "positive": b["positive"], "negative": b["negative"], "neutral_sentiment": b["neutral_sentiment"],
                "by_published_at": b["by_published_at"], "by_first_seen_at": b["by_first_seen_at"],
                "sources_throttled": sorted(b["throttled"]), "sources_error": sorted(b["errored"]),
                "sources_run": len(b["ran"]),
            }
            for b in buckets
        ],
    })


# ------------------------------------------------------------------ keywords

@president_bp.route("/president/keywords", methods=["GET"])
def keywords():
    window = request.args.get("window", "60m")
    if window != "60m":
        return jsonify({"error": "window must be 60m"}), 400
    now = datetime.utcnow()
    cur_start = analytics.floor_hour(now) - analytics.WINDOW  # last closed window
    prev_start = cur_start - analytics.WINDOW
    profile = active_profile()
    stopwords = analytics.load_stopwords()
    blocked = analytics.profile_tokens(profile)
    from services.president.profile import concept_index

    concepts = concept_index()
    windows = defaultdict(list)
    for item in _items_since(prev_start):
        start = analytics.floor_hour(analytics.event_time(item))
        if start in (cur_start, prev_start):
            windows[start].append(item)

    class Row:  # same shape as a stored WatchKeywordWindow row
        def __init__(self, slot):
            self.term, self.term_norm, self.script = slot["term"], slot["term"], slot["script"]
            self.count, self.distinct_sources, self.concept_id = slot["count"], len(slot["sources"]), slot["concept_id"]

    rows = {
        start: [Row(s) for s in analytics.count_window(windows[start], stopwords, blocked, concepts).values()]
        for start in (cur_start, prev_start)
    }
    terms, low_volume = analytics.trending(rows[cur_start], rows[prev_start], len(windows[cur_start]))
    return jsonify({
        "configured": bool(profile and profile.phrases),
        "window": window,
        "window_start": _iso(cur_start),
        "window_end": _iso(cur_start + analytics.WINDOW),
        "previous_window_start": _iso(prev_start),
        "window_items": len(windows[cur_start]),
        "previous_window_items": len(windows[prev_start]),
        "low_volume": low_volume,
        "gates": {"alpha": analytics.ALPHA, "min_count": analytics.MIN_COUNT,
                  "min_sources": analytics.MIN_SOURCES, "rising_ratio": analytics.RISING_RATIO},
        "terms": terms,
    })


def _term_context():
    from services.president.profile import concept_index

    profile = active_profile()
    return profile, analytics.load_stopwords(), analytics.profile_tokens(profile), concept_index()


def _stance_split(items):
    counts = Counter(item.stance for item in items)
    return {key: counts.get(key, 0) for key in ("support", "against", "neutral")}


def _sentiment_split(items):
    counts = Counter(item.sentiment for item in items)
    return {key: counts.get(key, 0) for key in ("positive", "negative", "neutral")}


@president_bp.route("/president/keywords/summary", methods=["GET"])
def keywords_summary():
    """Top keywords over the last N hours with each term's stance split.

    count = matched items whose title contains the term (once per item). Each number
    reproduces with GET /api/president/items?start=..&end=..&term=..[&stance=..].
    """
    hours = _int_arg("hours", 24, 1, 168)
    limit = _int_arg("limit", 40, 1, 200)
    now = datetime.utcnow()
    start = now - timedelta(hours=hours)
    profile, stopwords, blocked, concepts = _term_context()
    items = [i for i in _items_since(start) if start <= analytics.event_time(i) < now]
    by_term = defaultdict(list)
    for item in items:
        for term in analytics.terms_for(item.title_norm, stopwords, blocked):
            by_term[term].append(item)
    rows = []
    for term, members in by_term.items():
        rows.append({
            "term": term,
            "script": analytics.term_script(term, members[0].lang),
            "concept_id": concepts.get(term),
            "count": len(members),
            "distinct_sources": len({m.domain_or_account for m in members}),
            "stance": _stance_split(members),
            "sentiment": _sentiment_split(members),
            "last_seen": _iso(max(analytics.event_time(m) for m in members)),
        })
    rows.sort(key=lambda r: (-r["count"], -r["distinct_sources"], r["term"]))
    return jsonify({
        "configured": bool(profile and profile.phrases),
        "hours": hours,
        "start": _iso(start),
        "end": _iso(now),
        "items_considered": len(items),
        "stance_totals": _stance_split(items),
        "sentiment_totals": _sentiment_split(items),
        "terms": rows[:limit],
        "terms_total": len(rows),
    })


@president_bp.route("/president/keywords/history", methods=["GET"])
def keywords_history():
    """Hourly counts for one term, every hour present (zeros included)."""
    term = normalise(request.args.get("term") or "")
    if not term:
        return jsonify({"error": "term is required"}), 400
    hours = _int_arg("hours", 48, 1, 168)
    now = datetime.utcnow()
    end = analytics.floor_hour(now) + analytics.WINDOW
    start = end - timedelta(hours=hours)
    _, stopwords, blocked, _ = _term_context()
    buckets = {start + analytics.WINDOW * i: [] for i in range(hours)}
    for item in _items_since(start):
        hour = analytics.floor_hour(analytics.event_time(item))
        if hour in buckets and term in analytics.terms_for(item.title_norm, stopwords, blocked):
            buckets[hour].append(item)
    return jsonify({
        "term": term,
        "hours": hours,
        "points": [
            {
                "start": _iso(hour), "end": _iso(hour + analytics.WINDOW), "partial": hour + analytics.WINDOW > now,
                "count": len(members), "distinct_sources": len({m.domain_or_account for m in members}),
                **_stance_split(members),
            }
            for hour, members in sorted(buckets.items())
        ],
    })


# ------------------------------------------------------------------ narratives

@president_bp.route("/president/narratives", methods=["GET"])
def narratives():
    hours = _int_arg("hours", 24, 1, 168)
    now = datetime.utcnow()
    start = now - timedelta(hours=hours)
    items = [i for i in _items_since(start) if start <= analytics.event_time(i) <= now]
    clusters = analytics.cluster_items(items)
    note = None
    if len(clusters) < 5:
        note = (f"{_n(len(clusters), 'story').replace('storys', 'stories')} met the gate (≥3 items from ≥{analytics.CLUSTER_MIN_DOMAINS} "
                f"distinct domains/accounts) among {_n(len(items), 'matched item')}. Nothing is padded.")
    return jsonify({
        "hours": hours,
        "matched_items": len(items),
        "note": note,
        "narratives": [
            {
                "label": c["label"], "top_terms": c["top_terms"], "member_count": c["member_count"],
                "distinct_domains": c["distinct_domains"],
                "member_ids": [item.id for item in c["members"]],
                "samples": [item_json(item) for item in c["samples"]],
            }
            for c in clusters
        ],
    })


# ------------------------------------------------------------------ counter-narratives & mockery

def _window(max_hours=720):
    hours = _int_arg("hours", 24, 1, max_hours)
    now = datetime.utcnow()
    start = now - timedelta(hours=hours)
    return hours, start, now, [i for i in _items_since(start) if start <= analytics.event_time(i) <= now]


def _themes(pool, min_items=2, limit=15):
    """Terms shared by at least min_items items of the pool (a theme, below the narrative gate)."""
    _, stopwords, blocked, concepts = _term_context()
    by_term = defaultdict(list)
    for item in pool:
        for term in analytics.terms_for(item.title_norm, stopwords, blocked):
            by_term[term].append(item)
    rows = [
        {"term": term, "count": len(members), "distinct_sources": len({m.domain_or_account for m in members}),
         "concept_id": concepts.get(term), "stance": _stance_split(members), "tone": _tone_split(members)}
        for term, members in by_term.items() if len(members) >= min_items
    ]
    rows.sort(key=lambda r: (-r["count"], -r["distinct_sources"], r["term"]))
    return rows[:limit]


def _by_source(pool):
    counts = Counter(item.source_name for item in pool)
    return [{"source": name, "count": n} for name, n in counts.most_common()]


def _coverage(items):
    url, model = tone_llm_config()
    return {
        "items": len(items), "tone_classified": sum(1 for i in items if i.tone),
        "by_model": sum(1 for i in items if (i.tone_method or "").startswith("llm:")),
        "by_rules": sum(1 for i in items if i.tone and not (i.tone_method or "").startswith("llm:")),
        "llm": model if url else None,
    }


def _newest(pool, limit=50):
    return [item_json(i) for i in sorted(pool, key=lambda i: (analytics.event_time(i), i.id), reverse=True)[:limit]]


@president_bp.route("/president/counter-narratives", methods=["GET"])
def counter_narratives():
    """Critical coverage: against the office (stance) or critical / mocking in tone.

    Narratives use the same >=3-distinct-sources gate as /narratives; smaller recurring
    themes are listed separately and labelled as below that gate.
    """
    hours, start, now, items = _window()
    pool = [i for i in items if is_critical(i)]
    clusters = analytics.cluster_items(pool)
    note = None
    if not pool:
        note = f"No critical or mocking items among {_n(len(items), 'matched item')} in this period."
    elif not clusters:
        note = (f"{_n(len(pool), 'critical/mocking item')}, but no story reached the narrative gate "
                f"(≥3 items from ≥{analytics.CLUSTER_MIN_DOMAINS} distinct sources). Recurring themes are listed below when two or more items share one.")
    return jsonify({
        "hours": hours, "start": _iso(start), "end": _iso(now),
        "matched_items": len(items), "pool": len(pool),
        "split": {
            "against_stance": sum(1 for i in pool if i.stance == "against"),
            "criticism_tone": sum(1 for i in pool if i.tone == "criticism"),
            "mockery": sum(1 for i in pool if is_mockery(i)),
        },
        "coverage": _coverage(items),
        "note": note,
        "narratives": [
            {"label": c["label"], "top_terms": c["top_terms"], "member_count": c["member_count"],
             "distinct_domains": c["distinct_domains"], "member_ids": [m.id for m in c["members"]],
             "samples": [item_json(m) for m in c["samples"]]}
            for c in clusters
        ],
        "themes": _themes(pool),
        "by_source": _by_source(pool),
        "items": _newest(pool),
    })


@president_bp.route("/president/mockery", methods=["GET"])
def mockery():
    """Satire, memes and trolling aimed at the office-holder: what is being joked about.

    Lists posts and themes, and counts by outlet/platform. It does not rank or profile the
    individual accounts posting them.
    """
    hours, start, now, items = _window()
    pool = [i for i in items if is_mockery(i)]
    return jsonify({
        "hours": hours, "start": _iso(start), "end": _iso(now),
        "matched_items": len(items), "count": len(pool),
        "by_method": dict(Counter(i.tone_method or "mockery_cues" for i in pool)),
        "coverage": _coverage(items),
        "note": None if pool else f"No mocking or satirical items among {_n(len(items), 'matched item')} in this period.",
        "themes": _themes(pool),
        "by_source": _by_source(pool),
        "items": _newest(pool),
    })


# ------------------------------------------------------------------ social

def _compact(text):
    return "".join(ch for ch in normalise(text) if ch.isalnum())


def _x_trends(profile, limit=25):
    """Latest public X trend list for Pakistan (collected by the existing x_volume collector).

    Trend names and counts only: no tweets are read. A trend 'mentions the office' when a
    profile phrase appears in it once spaces, '#' and '_' are ignored (#AsifAliZardari).
    """
    from database.models import TrendPoint
    from sqlalchemy import func

    latest = TrendPoint.query.with_entities(func.max(TrendPoint.captured_at)).filter(TrendPoint.source == "x_volume").scalar()
    if latest is None:
        return {"captured_at": None, "trends": [], "office_trends_24h": []}
    rows = (TrendPoint.query.filter(TrendPoint.source == "x_volume", TrendPoint.captured_at == latest)
            .order_by(TrendPoint.rank.asc(), TrendPoint.volume.desc()).limit(limit).all())
    phrases = [_compact(p.phrase) for p in (profile.phrases if profile else ()) if _compact(p.phrase)]

    def matches(topic):
        compact = _compact(topic)
        return any(ph in compact for ph in phrases)

    since = datetime.utcnow() - timedelta(hours=24)
    seen = {}
    for row in TrendPoint.query.filter(TrendPoint.source.in_(("x_volume", "x_rank")), TrendPoint.captured_at >= since).all():
        if matches(row.topic):
            slot = seen.setdefault(row.topic, {"topic": row.topic, "latest_volume": None, "readings": 0,
                                               "last_seen": None, "_at": None})
            slot["readings"] += 1
            if slot["_at"] is None or row.captured_at > slot["_at"]:
                # Latest reading, not the peak: readings stored before the 2026-11-24 parser fix
                # could be inflated (365-day table, counts x1000) and age out within 7 days.
                slot["_at"], slot["latest_volume"] = row.captured_at, row.volume
                slot["last_seen"] = _iso(row.captured_at)
    return {
        "captured_at": _iso(latest),
        "trends": [{"topic": r.topic, "volume": r.volume, "rank": r.rank, "mentions_office": matches(r.topic)} for r in rows],
        "office_trends_24h": sorted(({k: v for k, v in t.items() if k != "_at"} for t in seen.values()),
                                    key=lambda t: -(t["latest_volume"] or 0)),
    }


@president_bp.route("/president/social", methods=["GET"])
def social():
    """Social platforms: volume, public engagement, most-engaged posts, and X trends.

    Engagement is what each platform reports publicly (likes, shares/reposts, replies, views).
    Posts are ranked by engagement; accounts are not aggregated or ranked.
    """
    hours, start, now, items = _window()
    pool = [i for i in items if i.source_name in SOCIAL_SOURCES]
    platforms = []
    for name in SOCIAL_SOURCES:
        rows = [i for i in pool if i.source_name == name]
        platforms.append({
            "source": name, "items": len(rows),
            "likes": sum(i.likes or 0 for i in rows), "shares": sum(i.shares or 0 for i in rows),
            "replies": sum(i.replies or 0 for i in rows), "views": sum(i.views or 0 for i in rows),
            "with_counts": sum(1 for i in rows if interactions(i) is not None or i.views is not None),
            "stance": _stance_split(rows), "tone": _tone_split(rows),
        })
    ranked = sorted([i for i in pool if interactions(i) is not None or i.views],
                    key=lambda i: ((interactions(i) or 0), (i.views or 0)), reverse=True)
    return jsonify({
        "hours": hours, "start": _iso(start), "end": _iso(now),
        "matched_items": len(items), "social_items": len(pool),
        "platforms": platforms,
        "top_engaged": [item_json(i) for i in ranked[:15]],
        "x": _x_trends(active_profile()),
        "note": None if pool else f"No social posts among {_n(len(items), 'matched item')} in this period.",
    })


# ------------------------------------------------------------------ response drafts

@president_bp.route("/president/model", methods=["GET"])
def president_model_status():
    """Which model (if any) refines tone and writes drafts, whether it answers, and the backlog."""
    from datetime import timezone

    from services.president import llm
    from services.president.tone import RULES_METHOD, pending_count, refine_count

    st = llm.status()
    last_ok = st.get("last_ok")
    return jsonify({
        "enabled": st["enabled"], "provider": st["provider"], "model": st["model"], "reachable": st["reachable"],
        "error": st.get("error"),
        "last_ok": datetime.fromtimestamp(last_ok, timezone.utc).isoformat().replace("+00:00", "Z") if last_ok else None,
        "tone_pending": pending_count(), "rules_only": refine_count(), "rules_method": RULES_METHOD,
    })


@president_bp.route("/president/drafts", methods=["POST"])
def drafts():
    """Draft official-response material for one critical theme.

    Uses a reachable model if one is configured (PRESIDENT_LLM_URL); otherwise, or if it fails,
    the built-in template fills in what the real items show and leaves claim slots blank.

    Body: {"term": "<theme term>"} or {"ids": [item ids]}, optional "hours" (default 72).
    Never posts anything; drafts are for human review.
    """
    from collections import Counter as _Counter

    from services.president.drafts import DraftUnavailable, config as draft_config, generate, template_draft
    from services.president.tone import model_status

    payload = request.get_json(silent=True) or {}
    hours = max(1, min(int(payload.get("hours") or 72), 720))
    start = datetime.utcnow() - timedelta(hours=hours)
    pool = [i for i in _items_since(start) if analytics.event_time(i) >= start and is_critical(i)]
    ids = {int(x) for x in payload.get("ids") or [] if str(x).isdigit()}
    term = normalise(payload.get("term") or "")
    if ids:
        pool = [i for i in pool if i.id in ids]
    elif term:
        _, stopwords, blocked, _ = _term_context()
        pool = [i for i in pool if term in analytics.terms_for(i.title_norm, stopwords, blocked)]
    else:
        return jsonify({"error": "Give a theme term or item ids"}), 400
    pool.sort(key=lambda i: (analytics.event_time(i), i.id), reverse=True)
    profile = active_profile()
    office = profile.office_title if profile else "the office"
    theme = payload.get("term") or "selected items"
    if not pool:
        return jsonify({"error": "No critical items for this theme.", "based_on": 0}), 503
    draft, model_error = None, None
    if draft_config()[0] and model_status()["reachable"]:
        try:
            draft = {**generate(office, theme, [i.title_raw for i in pool]), "method": "llm"}
        except DraftUnavailable as error:
            model_error = str(error)
    if draft is None:
        _, stopwords, blocked, _ = _term_context()
        counts = _Counter(t for i in pool for t in set(analytics.terms_for(i.title_norm, stopwords, blocked)))
        tags = [p.phrase for p in (profile.phrases if profile else []) if getattr(p, "use_as_tag", False)]
        draft = template_draft(office, theme, pool, tags, [t for t, _ in counts.most_common(8)])
    notice = ("Draft by an AI model. Verify every fact and review before posting." if draft["method"] == "llm" else
              "Built-in template from the real items: fill every [bracketed] blank with verified facts.")
    return jsonify({**draft, "based_on": len(pool), "source_items": [item_json(i) for i in pool[:10]],
                    "model_error": model_error, "notice": notice + " Nothing is posted automatically."})


# ------------------------------------------------------------------ overview breakdown

@president_bp.route("/president/breakdown", methods=["GET"])
def breakdown():
    """Where coverage comes from: origin (Pakistan / international by country / social),
    top sources, language, and the newest items. Every count reproduces with /items filters."""
    hours, start, now, items = _window()
    groups = Counter(origin_group(i) for i in items)
    countries = Counter(i.origin_country for i in items if origin_group(i) == "international")
    langs = Counter(i.lang for i in items)
    sources = Counter(i.source_name for i in items)
    return jsonify({
        "hours": hours, "start": _iso(start), "end": _iso(now), "matched_items": len(items),
        "origin": {key: groups.get(key, 0) for key in ("pakistan", "international", "social", "unknown")},
        "international_by_country": [{"country": c, "count": n} for c, n in countries.most_common()],
        "by_language": [{"lang": l, "count": n} for l, n in langs.most_common()],
        "by_source": [{"source": name, "count": n} for name, n in sources.most_common(12)],
        "latest": _newest(items, limit=8),
    })


# ------------------------------------------------------------------ items (audit view)

@president_bp.route("/president/items", methods=["GET"])
def items():
    page = _int_arg("page", 1, 1, 100000)
    per_page = _int_arg("per_page", 50, 1, 200)
    start = _parse_time(request.args.get("start"))
    end = _parse_time(request.args.get("end"))
    if start is None:
        start = datetime.utcnow() - timedelta(hours=_int_arg("hours", 24, 1, 24 * 30))
    query = WatchItem.query.filter(WatchItem.first_seen_at >= start - timedelta(days=2))
    for field, column in (("stance", WatchItem.stance), ("sentiment", WatchItem.sentiment),
                          ("tone", WatchItem.tone), ("source", WatchItem.source_name),
                          ("lang", WatchItem.lang), ("field", WatchItem.matched_field)):
        if request.args.get(field):
            query = query.filter(column == request.args[field])
    if request.args.get("phrase_id", type=int):
        query = query.filter(WatchItem.matched_phrase_id == request.args.get("phrase_id", type=int))
    ids = [int(part) for part in (request.args.get("ids") or "").split(",") if part.strip().isdigit()]
    if ids:
        query = query.filter(WatchItem.id.in_(ids))
    rows = [row for row in query.all()
            if start <= analytics.event_time(row) and (end is None or analytics.event_time(row) < end)]
    origin = (request.args.get("origin") or "").strip()
    if origin:
        groups = {"pakistan", "international", "social", "unknown"}
        rows = [row for row in rows if (origin_group(row) == origin if origin in groups else row.origin_country == origin)]
    if request.args.get("mockery") in ("1", "true"):
        rows = [row for row in rows if is_mockery(row)]
    if request.args.get("critical") in ("1", "true"):
        rows = [row for row in rows if is_critical(row)]
    term = normalise(request.args.get("term") or "")
    if term:
        # Same tokenizer as the keyword counts, so a keyword count always equals this list.
        _, stopwords, blocked, _ = _term_context()
        rows = [row for row in rows if term in analytics.terms_for(row.title_norm, stopwords, blocked)]
    rows.sort(key=lambda row: (analytics.event_time(row), row.id), reverse=True)
    total = len(rows)
    chunk = rows[(page - 1) * per_page: page * per_page]
    return jsonify({
        "total": total, "page": page, "per_page": per_page,
        "start": _iso(start), "end": _iso(end),
        "items": [item_json(row) for row in chunk],
    })
