from flask import Blueprint, jsonify, current_app, request
from sqlalchemy import func, case
from datetime import datetime, timedelta
from collections import Counter
import re

# Local Imports
from database.db import db
from database.models import SocialPost, TrendingTrend, SentimentSnapshot, YouTubeNews, TrendRank
from services.metadata import persist_metadata, sync_metadata
from services.collector import update_trending_keywords, fetch_pakistan_hashtags, CITY_COORDS
from services.parsers import clean_hashtag, split_hashtags
from services.forecasting import get_forecast_hashtags, get_forecast_tag_list
from scrapers.youtube_scraper import WINDOW_HISTORY_LENGTH


def _parse_iso_timestamp(value):
    if not value:
        return None
    try:
        return datetime.fromisoformat(value.replace('Z', '+00:00'))
    except ValueError:
        return None


# Live Monitoring helpers
TIME_FILTER_WINDOWS = {
    "1h": timedelta(hours=1),
    "2h": timedelta(hours=2),
    "3h": timedelta(hours=3),
    "4h": timedelta(hours=4),
}

SENTIMENT_SCORE_MAP = {
    "positive": 82,
    "neutral": 55,
    "negative": 32,
}

NEWS_LOGO_MAP = {
    "youtube video": "/youtube.avif",
    "gnews article": "/gnews.png",
}


def _normalize_time_filter(raw_filter: str) -> str:
    candidate = (raw_filter or "1h").strip().lower()
    return candidate if candidate in TIME_FILTER_WINDOWS else "1h"


def _split_hashtags(raw_value: str) -> list:
    return split_hashtags(raw_value)


def _sentiment_to_score(label: str):
    if not label:
        return None
    return SENTIMENT_SCORE_MAP.get(label.strip().lower())


def _generate_handle_from_text(value: str) -> str:
    if not value:
        return "#LivePulse"
    cleaned = re.sub(r"[^A-Za-z0-9]+", "", value)
    if not cleaned:
        return "#LivePulse"
    return f"#{cleaned[:18]}"


# Define the blueprint ONCE
api_bp = Blueprint('api_bp', __name__)

# --- 1. SYSTEM STATS & OVERVIEW ---

def _signed_percent(current: float, previous: float) -> str:
    """Change of `current` versus `previous` as a signed percentage string."""
    if not previous:
        return "0%"
    change = (current - previous) / previous * 100
    return f"{change:+.0f}%"


def _positive_share(query) -> float:
    total = query.count()
    if not total:
        return 0.0
    return query.filter(SocialPost.sentiment == 'positive').count() / total * 100


@api_bp.route('/stats', methods=['GET'])
def get_stats():
    """General system statistics for the dashboard (every number is measured, none are placeholders)."""
    total = SocialPost.query.count()
    now = datetime.utcnow()
    start_today = datetime(now.year, now.month, now.day)
    start_yesterday = start_today - timedelta(days=1)

    today_query = SocialPost.query.filter(SocialPost.created_at >= start_today)
    yesterday_query = SocialPost.query.filter(
        SocialPost.created_at >= start_yesterday,
        SocialPost.created_at < start_today
    )
    today_mentions = today_query.count()
    yesterday_mentions = yesterday_query.count()
    total_until_yesterday = max(0, total - today_mentions)

    positive = SocialPost.query.filter_by(sentiment='positive').count()
    positive_percent = round(positive / total * 100) if total else 0
    sentiment_delta = _positive_share(today_query) - _positive_share(yesterday_query)
    active_trends = TrendingTrend.query.count()
    fast_trends = TrendingTrend.query.filter(TrendingTrend.speed.in_(['FAST', 'VOLATILE'])).count()
    alerts = sync_metadata.get("high_volume_total", 0)

    return jsonify({
        "totalMentions": total,
        "totalMentionsUntilYesterday": total_until_yesterday,
        "todayMentions": today_mentions,
        "yesterdayMentions": yesterday_mentions,
        "positiveSentiment": positive,
        "positiveSentimentPercent": positive_percent,
        "activeTrends": active_trends,
        "fastTrends": fast_trends,
        "alerts": alerts,
        "mentionTrend": _signed_percent(today_mentions, yesterday_mentions),
        "sentimentTrend": f"{sentiment_delta:+.1f} pts" if yesterday_mentions and today_mentions else "0 pts",
    })

@api_bp.route('/overview', methods=['GET'])
def get_overview():
    """Consolidated overview data."""
    total = SocialPost.query.count()
    pos = SocialPost.query.filter_by(sentiment='positive').count()
    neu = SocialPost.query.filter_by(sentiment='neutral').count()
    neg = SocialPost.query.filter_by(sentiment='negative').count()

    return jsonify({
        "negative": neg,
        "neutral": neu,
        "positive": pos,
        "total_mentions": total,
        "has_data": total > 0,
        "last_sync": sync_metadata.get("last_updated", "Just now")
    })

# --- 2. TRENDS & KEYWORDS ---

@api_bp.route('/trends', methods=['GET'])
@api_bp.route('/trending-topics', methods=['GET'])
def get_trends():
    """Fetches the top 15 trends."""
    trends = TrendingTrend.query.order_by(TrendingTrend.count.desc()).limit(15).all()
    return jsonify([
        {
            "topic": t.topic,
            "count": t.count,
            "speed": t.speed,
            "last_updated": sync_metadata.get("last_updated", "Just now")
        } for t in trends
    ])

@api_bp.route('/trending-keywords', methods=['GET'])
def get_trending_keywords():
    """Returns hot keywords with frequency counts."""
    try:
        keyword_pairs = update_trending_keywords(current_app)
    except Exception as err:
        current_app.logger.warning(f"Keyword refresh failed: {err}")
        keyword_pairs = []

    keywords = [
        {"word": word, "frequency": freq}
        for word, freq in (keyword_pairs or [])
    ]
    return jsonify({"keywords": keywords})

@api_bp.route('/live-hashtags', methods=['GET'])
def get_live_hashtags():
    """Extracts only #hashtags."""
    def _clean_tag(raw_tag: str) -> str:
        if not raw_tag:
            return ""
        tag = str(raw_tag).strip()
        if not tag:
            return ""
        if tag.startswith('#'):
            tag = tag[1:]
        tag = re.sub(r"\s+", "", tag, flags=re.UNICODE)
        tag = re.sub(r"\W+", "", tag, flags=re.UNICODE)
        if not tag or tag.isdigit() or len(tag) < 2:
            return ""
        return f"#{tag}"

    cached_tags = sync_metadata.get("live_hashtags") or []
    refreshed_at_raw = sync_metadata.get("live_hashtags_refreshed_at")
    refreshed_at = None
    if refreshed_at_raw:
        try:
            refreshed_at = datetime.fromisoformat(refreshed_at_raw)
        except ValueError:
            refreshed_at = None

    now = datetime.utcnow()
    stale_cache = True
    if cached_tags:
        if refreshed_at:
            stale_cache = (now - refreshed_at) > timedelta(minutes=5)
        else:
            stale_cache = False

    raw_tags = list(cached_tags)

    if stale_cache:
        try:
            fetched_tags = fetch_pakistan_hashtags()
            if fetched_tags:
                clipped = fetched_tags[:15]
                sync_metadata["live_hashtags"] = clipped
                sync_metadata["live_hashtags_refreshed_at"] = now.isoformat()
                persist_metadata()
                raw_tags = clipped
            else:
                raw_tags = []
        except Exception as err:
            current_app.logger.warning(f"Live hashtag fetch fallback failed: {err}")
            raw_tags = []

    if not raw_tags:
        fallback = get_forecast_tag_list(limit=15)
        if fallback:
            sync_metadata["live_hashtags"] = fallback
            sync_metadata["live_hashtags_refreshed_at"] = now.isoformat()
            raw_tags = list(fallback)
        elif cached_tags:
            raw_tags = list(cached_tags)

    volumes_map = sync_metadata.get("live_hashtag_volumes") or {}
    blocked_hashtags = sync_metadata.get("blocked_hashtags", [])
    blocked_lookup = {tag.lower() for tag in blocked_hashtags if isinstance(tag, str)}

    hashtags = []
    ordered_volumes = {}
    seen = set()

    for raw_tag in raw_tags:
        cleaned = _clean_tag(raw_tag)
        if not cleaned:
            continue
        if cleaned.lower() in blocked_lookup:
            continue
        if cleaned in seen:
            continue
        seen.add(cleaned)
        hashtags.append(cleaned)
        if cleaned in volumes_map:
            ordered_volumes[cleaned] = volumes_map[cleaned]
        if len(hashtags) == 15:
            break

    return jsonify({
        "status": "success",
        "hashtags": hashtags,
        "volumes": ordered_volumes,
        "refreshed_at": refreshed_at.isoformat() if refreshed_at else None,
    })

@api_bp.route('/hashtag-volumes', methods=['GET'])
def get_hashtag_volumes():
    """Returns hashtag counts from recent SocialPost records."""
    recent_window = datetime.utcnow() - timedelta(hours=24)
    posts = SocialPost.query.filter(
        SocialPost.created_at >= recent_window,
        SocialPost.hashtag.isnot(None),
        SocialPost.hashtag != ""
    ).all()

    tag_counter = Counter()
    for post in posts:
        for normalized in split_hashtags(post.hashtag):
            tag_counter[normalized] += 1

    top_tags = tag_counter.most_common(15)
    return jsonify([
        {"hashtag": tag, "count": count}
        for tag, count in top_tags
    ])

@api_bp.route('/forecasting-hashtags', methods=['GET'])
def get_forecasting_hashtags():
    """Hashtag volumes for forecasting sourced from database."""
    data = get_forecast_hashtags(limit=15)
    return jsonify({"hashtags": data})


@api_bp.route('/trendrank-history', methods=['GET'])
def get_trendrank_history():
    """Returns latest-hour TrendRank leaders with their ranks across the last 8 hours."""
    hours_count = 8
    latest_record_time = db.session.query(func.max(TrendRank.captured_at)).scalar()
    if not latest_record_time:
        return jsonify({"hours": [], "hashtags": []})

    current_hour = latest_record_time.replace(minute=0, second=0, microsecond=0)
    now = latest_record_time

    buckets = []
    for i in range(hours_count):
        start = current_hour - timedelta(hours=(hours_count - 1 - i))
        end = start + timedelta(hours=1)
        buckets.append((start, end))

    window_start = buckets[0][0]
    latest_window_start, latest_window_end = buckets[-1]
    hours_labels = [start.strftime("%H:%M") for start, _ in buckets]

    rank_history = {}
    latest_hour_summary = {}

    records = TrendRank.query.filter(
        TrendRank.captured_at >= window_start,
        TrendRank.captured_at < latest_window_end
    ).all()

    for record in records:
        hashtag = (record.hashtag or '').strip()
        if not hashtag:
            continue
        captured_at = record.captured_at or now
        if captured_at < window_start or captured_at >= latest_window_end:
            continue

        elapsed_hours = int((captured_at - window_start).total_seconds() // 3600)
        if elapsed_hours < 0 or elapsed_hours >= hours_count:
            continue

        rank_value = int(record.rank or 0)
        if rank_value <= 0:
            continue

        history = rank_history.setdefault(hashtag, [0] * hours_count)
        current_rank = history[elapsed_hours]
        if current_rank == 0 or rank_value < current_rank:
            history[elapsed_hours] = rank_value

        if latest_window_start <= captured_at < latest_window_end:
            summary = latest_hour_summary.get(hashtag)
            should_update = False
            if summary is None or captured_at > summary["captured_at"]:
                should_update = True
            elif captured_at == summary["captured_at"] and record.id > summary["record_id"]:
                should_update = True

            if should_update:
                latest_hour_summary[hashtag] = {
                    "rank": rank_value,
                    "captured_at": captured_at,
                    "record_id": record.id,
                }

    ordered_hashtags = []
    if latest_hour_summary:
        ordered_hashtags = sorted(
            latest_hour_summary.items(),
            key=lambda item: (
                item[1]["rank"],
                -(item[1]["captured_at"].timestamp()),
            ),
        )
    else:
        fallback_scores = []
        for name, series in rank_history.items():
            non_zero = [value for value in series if value]
            if not non_zero:
                continue
            fallback_scores.append((name, min(non_zero), sum(1 for value in series if value)))
        fallback_scores.sort(key=lambda item: (item[1], -item[2]))
        ordered_hashtags = [
            (name, {"rank": best, "captured_at": window_start, "record_id": 0})
            for name, best, count in fallback_scores
        ]

    latest_bucket_records = sorted(
        [
            record for record in records
            if latest_window_start <= (record.captured_at or now) < latest_window_end
        ],
        key=lambda rec: (
            int(rec.rank or 0) if rec.rank else 9999,
            -((rec.captured_at or now).timestamp()),
            rec.id or 0,
        )
    )

    top_hashtag_names = []
    snapshot_meta = {}
    for rec in latest_bucket_records:
        hashtag = (rec.hashtag or '').strip()
        if not hashtag or hashtag in snapshot_meta:
            continue
        snapshot_meta[hashtag] = {
            "rank": int(rec.rank or 0),
            "captured_at": rec.captured_at or now,
        }
        top_hashtag_names.append(hashtag)
        if len(top_hashtag_names) == 5:
            break

    if len(top_hashtag_names) < 5:
        for name, _ in ordered_hashtags:
            if name in snapshot_meta:
                continue
            top_hashtag_names.append(name)
            if len(top_hashtag_names) == 5:
                break

    actual_series_map = {tag: rank_history.get(tag, [0] * hours_count) for tag in top_hashtag_names}
    display_series_map = {tag: [0] * hours_count for tag in top_hashtag_names}

    for hour_idx in range(hours_count):
        hour_values = []
        for tag in top_hashtag_names:
            tag_series = actual_series_map[tag]
            value = tag_series[hour_idx] if hour_idx < len(tag_series) else 0
            if value > 0:
                hour_values.append((tag, value))
        hour_values.sort(key=lambda item: item[1])
        for position, (tag, _) in enumerate(hour_values, start=1):
            display_series_map[tag][hour_idx] = position

    response_hashtags = []
    for idx, hashtag in enumerate(top_hashtag_names):
        actual_series = actual_series_map.get(hashtag, [0] * hours_count)
        display_series = display_series_map.get(hashtag, [0] * hours_count)
        latest_rank = snapshot_meta.get(hashtag, {}).get("rank")
        if latest_rank is None:
            latest_rank = latest_hour_summary.get(hashtag, {}).get("rank")
        if latest_rank is None:
            non_zero = [value for value in actual_series if value]
            latest_rank = min(non_zero) if non_zero else 0
        display_rank = idx + 1
        response_hashtags.append({
            "hashtag": hashtag,
            "latest_rank": display_rank,
            "actual_rank": latest_rank,
            "series": [
                {"hour": hours_labels[hour_idx], "rank": display_series[hour_idx]}
                for hour_idx in range(hours_count)
            ],
            "actual_series": [
                {"hour": hours_labels[hour_idx], "rank": actual_series[hour_idx] if hour_idx < len(actual_series) else 0}
                for hour_idx in range(hours_count)
            ],
        })

    return jsonify({
        "hours": hours_labels,
        "hashtags": response_hashtags,
    })

# --- 3. GEOGRAPHICAL & HISTORY ---

@api_bp.route('/city-activity', methods=['GET'])
def get_city_activity():
    """Aggregates mentions by city (only headlines that actually name a place)."""
    results = db.session.query(
        SocialPost.city,
        func.count(SocialPost.id).label('count')
    ).filter(SocialPost.city.isnot(None)).group_by(SocialPost.city).all()

    return jsonify([
        {
            "name": f"{city}: {count}",
            "lat": CITY_COORDS[city]["lat"],
            "lon": CITY_COORDS[city]["lon"],
            "mentions": CITY_COORDS[city]["province"],
            "value": count
        } for city, count in sorted(results, key=lambda row: -row[1]) if city in CITY_COORDS
    ])

@api_bp.route('/sentiment-history', methods=['GET'])
def get_sentiment_history():
    """Historical sentiment snapshots for charts."""
    history = SentimentSnapshot.query.order_by(SentimentSnapshot.timestamp.desc()).limit(24).all()
    return jsonify([{
        "time": h.timestamp.strftime("%H:%M"),
        "positive": h.positive,
        "neutral": h.neutral,
        "negative": h.negative
    } for h in reversed(history)])

@api_bp.route('/recent-spikes', methods=['GET'])
def get_recent_spikes():
    """Endpoint for the spike logs."""
    alerts = sync_metadata.get("spike_alerts", [])
    return jsonify({
        "status": "success",
        "count": len(alerts),
        "total": sync_metadata.get("spike_alert_total", len(alerts)),
        "high_volume_total": sync_metadata.get("high_volume_total", 0),
        "alerts": alerts
    })

@api_bp.route('/live-monitoring', methods=['GET'])
def get_live_monitoring_feed():
    """
    Returns news snapshots based on the frontend's 'time_filter' (1h, 2h, etc).
    """
    # 1. Get the filter string from the frontend (e.g., "2h")
    raw_filter = request.args.get('time_filter', '1h')
    
    try:
        requested_hour = int(''.join(filter(str.isdigit, raw_filter)))
    except (ValueError, TypeError):
        requested_hour = 1
    hours = max(1, min(requested_hour, WINDOW_HISTORY_LENGTH))
    since = datetime.utcnow() - timedelta(hours=hours)

    limit = max(1, min(request.args.get('limit', 20, type=int), 100))
    query = YouTubeNews.query.filter(YouTubeNews.captured_at >= since)
    videos = query.order_by(
        YouTubeNews.captured_at.desc(),
        YouTubeNews.published_at.desc().nullslast()
    ).limit(limit).all()

    items = [
        {
            "id": v.id,
            "title": v.title,
            "description": v.description,
            "published_at": v.published_at.isoformat() if v.published_at else None,
            "url": v.url,
            "source": v.source,
            "captured_at": v.captured_at.isoformat() if v.captured_at else None,
            "window_index": v.window_index,
        }
        for v in videos
    ]

    return jsonify({
        "applied_filter": raw_filter,
        "window_hours": hours,
        "since": since.isoformat() + "Z",
        "count": len(items),
        "posts": items
    })