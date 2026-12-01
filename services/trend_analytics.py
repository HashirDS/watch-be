"""Timeline, movers and spike logic on top of the TrendPoint time series."""
from datetime import datetime, timedelta

from sqlalchemy import func

from config import env_int, trend_fast_volume
from database.db import db
from database.models import TrendPoint

WINDOWS = {
    "15m": timedelta(minutes=15),
    "30m": timedelta(minutes=30),
    "1h": timedelta(hours=1),
    "3h": timedelta(hours=3),
    "6h": timedelta(hours=6),
    "12h": timedelta(hours=12),
    "24h": timedelta(hours=24),
    "7d": timedelta(days=7),
}


def normalize_window(raw, default: str = "1h") -> str:
    candidate = (raw or default).strip().lower()
    return candidate if candidate in WINDOWS else default


def _iso(moment):
    return moment.isoformat() + "Z" if moment else None


def latest_snapshot_time(source: str, before=None):
    query = db.session.query(func.max(TrendPoint.captured_at)).filter(TrendPoint.source == source)
    if before is not None:
        query = query.filter(TrendPoint.captured_at <= before)
    return query.scalar()


def snapshot_items(source: str, captured_at) -> list:
    if captured_at is None:
        return []
    rows = (
        TrendPoint.query
        .filter(TrendPoint.source == source, TrendPoint.captured_at == captured_at)
        .order_by(TrendPoint.rank.asc(), TrendPoint.volume.desc())
        .all()
    )
    return [
        {"topic": r.topic, "volume": int(r.volume or 0), "rank": int(r.rank or 0), "link": r.link}
        for r in rows
    ]


def available_sources() -> list:
    rows = db.session.query(TrendPoint.source).distinct().all()
    return sorted(row[0] for row in rows)


def multi_source_latest(limit: int = 10) -> dict:
    result = {}
    for source in available_sources():
        moment = latest_snapshot_time(source)
        result[source] = {"captured_at": _iso(moment), "items": snapshot_items(source, moment)[:limit]}
    return result


def timeline(source: str, window: str = "1h", topics=None, limit: int = 5, now=None) -> dict:
    """Per-topic series of every observation inside the window (minute resolution)."""
    window = normalize_window(window)
    now = now or datetime.utcnow()
    start = now - WINDOWS[window]
    if not topics:
        latest = snapshot_items(source, latest_snapshot_time(source))
        latest.sort(key=lambda item: (-item["volume"], item["rank"]))
        topics = [item["topic"] for item in latest[:max(1, limit)]]
    series = []
    if topics:
        rows = (
            TrendPoint.query
            .filter(
                TrendPoint.source == source,
                TrendPoint.captured_at >= start,
                TrendPoint.topic.in_(topics),
            )
            .order_by(TrendPoint.captured_at.asc())
            .all()
        )
        grouped = {topic: [] for topic in topics}
        for row in rows:
            grouped[row.topic].append({
                "t": _iso(row.captured_at),
                "volume": int(row.volume or 0),
                "rank": int(row.rank or 0),
            })
        series = [{"topic": topic, "points": grouped[topic]} for topic in topics]
    return {"source": source, "window": window, "from": _iso(start), "to": _iso(now), "series": series}


def movers(source: str, window: str = "1h", limit: int = 10) -> dict:
    """Compares the newest snapshot with the one from `window` ago."""
    window = normalize_window(window)
    latest_at = latest_snapshot_time(source)
    empty = {
        "source": source, "window": window, "latest_at": _iso(latest_at), "baseline_at": None,
        "rising": [], "falling": [], "new": [], "dropped": [],
    }
    if latest_at is None:
        return empty
    baseline_at = latest_snapshot_time(source, before=latest_at - WINDOWS[window])
    if baseline_at is None:
        # Not enough history yet: fall back to the oldest snapshot we have inside the window.
        baseline_at = (
            db.session.query(func.min(TrendPoint.captured_at))
            .filter(TrendPoint.source == source, TrendPoint.captured_at < latest_at)
            .scalar()
        )
    if baseline_at is None:
        return empty

    current = {item["topic"]: item for item in snapshot_items(source, latest_at)}
    previous = {item["topic"]: item for item in snapshot_items(source, baseline_at)}
    use_volume = any(item["volume"] for item in current.values())

    rising, falling, fresh = [], [], []
    for topic, item in current.items():
        before = previous.get(topic)
        if before is None:
            fresh.append({**item, "previous_volume": None, "previous_rank": None})
            continue
        if use_volume:
            change = item["volume"] - before["volume"]
            percent = round(change / before["volume"] * 100, 1) if before["volume"] else None
        else:
            change = before["rank"] - item["rank"]  # positive = climbed
            percent = None
        entry = {
            **item,
            "previous_volume": before["volume"],
            "previous_rank": before["rank"],
            "change": change,
            "change_percent": percent,
        }
        if change > 0:
            rising.append(entry)
        elif change < 0:
            falling.append(entry)
    rising.sort(key=lambda e: -e["change"])
    falling.sort(key=lambda e: e["change"])
    fresh.sort(key=lambda e: (-e["volume"], e["rank"]))
    dropped = [previous[topic] for topic in previous if topic not in current]
    return {
        "source": source,
        "window": window,
        "metric": "volume" if use_volume else "rank",
        "latest_at": _iso(latest_at),
        "baseline_at": _iso(baseline_at),
        "rising": rising[:limit],
        "falling": falling[:limit],
        "new": fresh[:limit],
        "dropped": dropped[:limit],
    }


def detect_spikes(source: str = "x_volume", window: str = "1h") -> list:
    """Alerts for topics that are very large, growing fast, or newly arrived and already big."""
    min_volume = env_int("SPIKE_MIN_VOLUME", 50_000)
    growth = env_int("SPIKE_GROWTH_PERCENT", 100)
    fast = trend_fast_volume()
    report = movers(source, window=window, limit=50)
    alerts, seen = [], set()

    def _add(item, level, reason):
        if item["topic"] in seen:
            return
        seen.add(item["topic"])
        alerts.append({
            "topic": item["topic"],
            "level": level,
            "volume": item["volume"],
            "reason": reason,
        })

    for item in snapshot_items(source, latest_snapshot_time(source)):
        if item["volume"] >= min_volume:
            _add(item, "HIGH", f"Volume now {item['volume']:,}.")
    for item in report["rising"]:
        percent = item.get("change_percent")
        if percent is not None and percent >= growth and item["volume"] >= max(1_000, fast // 5):
            _add(item, "HIGH" if item["volume"] >= fast else "MEDIUM",
                 f"Up {percent:.0f}% in {report['window']} to {item['volume']:,}.")
    for item in report["new"]:
        if item["volume"] >= fast:
            _add(item, "MEDIUM", f"New trend, already {item['volume']:,}.")
    return alerts
