"""Live-trend, multi-source, world-event and health endpoints."""
from datetime import datetime, timedelta

from flask import Blueprint, jsonify, request

from database.models import SocialPost
from services import live_sources, trend_analytics
from services.sources import snapshot as sources_snapshot

live_bp = Blueprint("live_bp", __name__)


@live_bp.route("/health", methods=["GET"])
def health():
    return jsonify({"status": "ok", "time": datetime.utcnow().isoformat() + "Z"})


@live_bp.route("/health/sources", methods=["GET"])
def health_sources():
    from services.president.health import president_sources

    sources = sources_snapshot()
    # Existing collectors: same fields as before, plus the common health fields.
    # They keep no fetch log, so items_matched and throttle_count_24h are null (not tracked).
    for info in sources.values():
        info.setdefault("last_status", info.get("status"))
        info.setdefault("last_run_at", max(
            (info.get(key) for key in ("last_success", "last_error_at", "last_checked") if info.get(key)),
            default=None,
        ))
        info.setdefault("items_fetched", info.get("items"))
        info.setdefault("items_matched", None)
        info.setdefault("throttle_count_24h", None)
    # healthy/failing keep their old meaning: the existing collectors only.
    existing = {name: info for name, info in sources.items() if not name.startswith("president:")}
    failing = [name for name, info in existing.items() if info.get("status") == "error"]
    # Presidential Watch connectors: read from watch_fetch_log, so they survive restarts.
    watch = president_sources()
    sources = {**existing, **watch}
    return jsonify({
        "checked_at": datetime.utcnow().isoformat() + "Z",
        "healthy": len(existing) - len(failing),
        "failing": failing,
        "president_failing": [n for n, i in watch.items() if i["status"] == "error"],
        "throttled": [n for n, i in sources.items() if i.get("status") == "throttled"],
        "sources": sources,
    })


@live_bp.route("/trends/sources", methods=["GET"])
def trends_sources():
    limit = max(1, min(request.args.get("limit", 10, type=int), 50))
    return jsonify({
        "labels": live_sources.SOURCE_LABELS,
        "sources": trend_analytics.multi_source_latest(limit=limit),
    })


@live_bp.route("/trends/timeline", methods=["GET"])
def trends_timeline():
    source = request.args.get("source", "x_volume")
    raw_topics = request.args.get("topics") or request.args.get("topic") or ""
    topics = [t.strip() for t in raw_topics.split(",") if t.strip()]
    limit = max(1, min(request.args.get("limit", 5, type=int), 20))
    return jsonify(trend_analytics.timeline(
        source, window=request.args.get("window", "1h"), topics=topics, limit=limit,
    ))


@live_bp.route("/trends/movers", methods=["GET"])
def trends_movers():
    limit = max(1, min(request.args.get("limit", 10, type=int), 50))
    return jsonify(trend_analytics.movers(
        request.args.get("source", "x_volume"), window=request.args.get("window", "1h"), limit=limit,
    ))


@live_bp.route("/news/latest", methods=["GET"])
def news_latest():
    """Headlines collected in the last N minutes (default 60)."""
    minutes = max(1, min(request.args.get("minutes", 60, type=int), 7 * 24 * 60))
    limit = max(1, min(request.args.get("limit", 50, type=int), 200))
    since = datetime.utcnow() - timedelta(minutes=minutes)
    posts = (
        SocialPost.query.filter(SocialPost.created_at >= since)
        .order_by(SocialPost.created_at.desc())
        .limit(limit)
        .all()
    )
    return jsonify({
        "minutes": minutes,
        "count": len(posts),
        "items": [
            {
                "id": p.id,
                "source": p.source,
                "text": p.text,
                "sentiment": p.sentiment,
                "city": p.city,
                "created_at": p.created_at.isoformat() + "Z" if p.created_at else None,
            }
            for p in posts
        ],
    })


def _external(loader, key):
    try:
        items = loader()
    except Exception as error:  # noqa: BLE001 - report upstream outages clearly
        return jsonify({"error": "upstream_unavailable", "detail": str(error)[:200], key: []}), 502
    return jsonify({"count": len(items), key: items})


@live_bp.route("/news/volume", methods=["GET"])
def news_volume():
    timespan = request.args.get("timespan", "24h")
    if timespan not in ("3h", "6h", "12h", "24h", "3d", "7d"):
        timespan = "24h"
    return _external(lambda: live_sources.gdelt_news_volume(timespan), "points")


@live_bp.route("/world/earthquakes", methods=["GET"])
def world_earthquakes():
    return _external(live_sources.world_earthquakes, "events")


@live_bp.route("/world/events", methods=["GET"])
def world_events():
    return _external(live_sources.world_natural_events, "events")


@live_bp.route("/world/disasters", methods=["GET"])
def world_disasters():
    return _external(live_sources.world_disaster_alerts, "events")
