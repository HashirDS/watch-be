"""Fetch -> gate -> stance -> store, with one watch_fetch_log row per connector run.

An empty profile means no connector is called: every run is logged as skipped with the
reason, and nothing is stored. Unmatched items are dropped, never counted.
"""
import os
import time
from datetime import datetime

from database.db import db
from database.models import WatchFetchLog, WatchItem
from services.sources import record_status

from .connectors import build_connectors, robots
from .connectors.base import FetchResult
from .profile import active_profile, match
from .stance import stance_for
from .text import normalise, script_of

from .sentiment import METHOD as SENTIMENT_METHOD, headline_sentiment  # noqa: E402,F401

_LANG_CODES = {"en": "en", "eng": "en", "english": "en", "ur": "ur", "urd": "ur", "urdu": "ur"}


def item_lang(raw, phrase):
    hint = _LANG_CODES.get(str(raw.lang_hint or "").lower())
    lang = hint or script_of(raw.title)
    if phrase.script == "roman" and lang != "ur":
        return "roman"  # a roman-Urdu phrase matched Latin text: the best signal we have
    return lang


def process_item(raw, profile, now):
    """Return a new WatchItem if the item passes the gate, else None. Does not commit."""
    title_norm = normalise(raw.title)
    body_norm = normalise(raw.body) if raw.body else ""
    hit = match(title_norm, body_norm, profile.phrases)
    if hit is None:
        return None
    phrase, field = hit
    lang = item_lang(raw, phrase)
    stance = stance_for(title_norm, body_norm, field, phrase.phrase_norm, "ur" if lang == "ur" else "en")
    return WatchItem(
        source_name=raw.source_name[:60],
        source_item_id=raw.source_item_id,
        url=raw.url[:1000],
        title_raw=raw.title,
        title_norm=title_norm,
        body_raw=raw.body,
        lang=lang,
        published_at=raw.published_at,
        first_seen_at=now,
        matched_phrase_id=phrase.id,
        matched_phrase_text=phrase.phrase,
        matched_field=field,
        stance=stance.stance,
        stance_confidence=stance.confidence,
        stance_method=stance.method,
        sentiment=headline_sentiment(raw.title),
        sentiment_method=SENTIMENT_METHOD,
        domain_or_account=(raw.domain_or_account or "unknown")[:200],
    )


def apply_metrics(row, raw, now):
    """Copy the platform's public counts onto the row. Only fields the platform gave are set."""
    if not raw.metrics:
        return False
    changed = False
    for key in ("likes", "shares", "replies", "views"):
        value = raw.metrics.get(key)
        if isinstance(value, int) and value >= 0 and getattr(row, key) != value:
            setattr(row, key, value)
            changed = True
    if changed or row.metrics_at is None:
        row.metrics_at = now
    return changed


def run_connector(connector, profile=None, now=None):
    """Run one connector once and log it. Returns a summary dict."""
    started = datetime.utcnow()
    blocked = [u for u in connector.robots_urls() if connector.respect_robots and robots.enabled()
               and profile is not None and not robots.allowed(u)]
    if profile is None:
        result = FetchResult("skipped", error_text="no active watch profile configured")
    elif blocked:
        result = FetchResult("skipped", error_text=f"robots.txt disallows {blocked[0]}")
    else:
        try:
            result = connector.fetch(profile)
        except Exception as error:  # noqa: BLE001 - a broken source must not stop the loop
            result = FetchResult("error", None, error_text=f"{type(error).__name__}: {error}"[:300])
    now = now or datetime.utcnow()
    matched = stored = 0
    if result.items and profile is not None:
        urls = [item.url for item in result.items]
        known_rows = {row.url: row for row in WatchItem.query.filter(WatchItem.url.in_(urls)).all()}
        known = set(known_rows)
        for raw in result.items:
            if raw.url in known:
                if raw.url in known_rows:
                    apply_metrics(known_rows[raw.url], raw, now)  # engagement grows; keep it current
                # Already stored on an earlier run: it matched then, so it still counts as matched.
                matched += 1
                continue
            row = process_item(raw, profile, now)
            if row is None:
                continue
            row.origin_country = (raw.origin_country or connector.origin_country or None)
            apply_metrics(row, raw, now)
            matched += 1
            stored += 1
            known.add(raw.url)
            db.session.add(row)
    db.session.add(WatchFetchLog(
        source_name=connector.name,
        started_at=started,
        finished_at=datetime.utcnow(),
        status=result.status,
        http_status=result.http_status,
        items_fetched=len(result.items),
        items_matched=matched,
        error_text=result.error_text,
    ))
    db.session.commit()
    record_status(f"president:{connector.name}", result.status, len(result.items), result.error_text)
    return {
        "source": connector.name, "status": result.status, "http_status": result.http_status,
        "fetched": len(result.items), "matched": matched, "stored": stored, "error": result.error_text,
    }


# ------------------------------------------------------------------- scheduler
_state = {"connectors": None}


def connectors():
    if _state["connectors"] is None:
        _state["connectors"] = build_connectors()
    return _state["connectors"]


def run_president_scheduler(app):
    """Runs each enabled connector on its own interval, staggered at start-up."""
    from .analytics import refresh_analytics

    tick = max(5, int(os.getenv("PRESIDENT_TICK_S", "15")))
    stagger = max(0, int(os.getenv("PRESIDENT_START_STAGGER_S", "20")))
    analytics_every = max(60, int(os.getenv("PRESIDENT_ANALYTICS_S", "300")))
    start = time.time() + 30
    due = {c.name: start + index * stagger for index, c in enumerate(c for c in connectors() if c.enabled)}
    next_analytics = start
    print(f"🏛️ [President] Watch worker active: {len(due)} connectors, tick {tick}s.")
    while True:
        for connector in connectors():
            if not connector.enabled or time.time() < due[connector.name]:
                continue
            try:
                with app.app_context():
                    summary = run_connector(connector, active_profile())
                print(f"🏛️ [President] {summary['source']}: {summary['status']} "
                      f"fetched={summary['fetched']} matched={summary['matched']} stored={summary['stored']}")
            except Exception as error:  # noqa: BLE001
                with app.app_context():
                    db.session.rollback()
                print(f"⚠️ [President] {connector.name}: {error}")
            due[connector.name] = time.time() + connector.interval_s
        if time.time() >= next_analytics:
            try:
                with app.app_context():
                    refresh_analytics()
            except Exception as error:  # noqa: BLE001
                with app.app_context():
                    db.session.rollback()
                print(f"⚠️ [President] analytics: {error}")
            next_analytics = time.time() + analytics_every
        time.sleep(tick)


