from collections import Counter
from datetime import datetime, timedelta

from database.models import TrendingTrend, SocialPost
from services.metadata import sync_metadata


def _normalize_tag(tag: str) -> str:
    if not tag:
        return ""
    tag = tag.strip()
    if not tag:
        return ""
    return tag if tag.startswith('#') else f"#{tag.lstrip('#').strip()}"


def get_forecast_hashtags(limit: int = 15):
    """Return hashtag volumes prioritizing recent SocialPost activity with trend speed."""
    recent_window = datetime.utcnow() - timedelta(hours=24)
    posts = SocialPost.query.filter(
        SocialPost.created_at >= recent_window,
        SocialPost.hashtag.isnot(None),
        SocialPost.hashtag != ""
    ).all()

    tag_counter = Counter()
    for post in posts:
        tags = [t.strip() for t in (post.hashtag or "").split(',') if t.strip()]
        for tag in tags:
            normalized = _normalize_tag(tag)
            if normalized:
                tag_counter[normalized] += 1

    live_volume_map = sync_metadata.get("live_hashtag_volumes") or {}

    trends = TrendingTrend.query.order_by(TrendingTrend.count.desc()).limit(limit).all()

    if tag_counter:
        combined = {}
        for tag, count in tag_counter.items():
            combined[tag] = {
                "hashtag": tag,
                "count": int(count),
                "speed": "STABLE"
            }

        for trend in trends:
            if not trend.topic:
                continue
            tag = _normalize_tag(trend.topic)
            if not tag:
                continue
            entry = combined.setdefault(tag, {
                "hashtag": tag,
                "count": 0,
                "speed": "STABLE"
            })
            if entry["count"] <= 0 and trend.count:
                entry["count"] = int(trend.count)
            entry["speed"] = trend.speed or entry["speed"]
            live_volume = int(live_volume_map.get(tag) or 0)
            if live_volume > entry["count"]:
                entry["count"] = live_volume

        for tag, volume in live_volume_map.items():
            entry = combined.setdefault(tag, {
                "hashtag": tag,
                "count": 0,
                "speed": "STABLE"
            })
            if volume > entry["count"]:
                entry["count"] = int(volume)

        ranked = sorted(
            combined.values(),
            key=lambda item: item.get("count", 0),
            reverse=True
        )
        return ranked[:limit]

    results = []
    for trend in trends:
        if not trend.topic:
            continue
        tag = _normalize_tag(trend.topic)
        if not tag:
            continue
        count_value = int(trend.count or 0)
        live_volume = int(live_volume_map.get(tag) or 0)
        if live_volume > count_value:
            count_value = live_volume
        results.append({
            "hashtag": tag,
            "count": count_value,
            "speed": trend.speed or "STABLE"
        })

    if results:
        return results

    if live_volume_map:
        fallback_from_live = []
        for tag, volume in live_volume_map.items():
            fallback_from_live.append({
                "hashtag": tag,
                "count": int(volume),
                "speed": "STABLE"
            })
        if fallback_from_live:
            return fallback_from_live[:limit]

    fallback = []
    for tag, count in tag_counter.most_common(limit):
        fallback.append({
            "hashtag": tag,
            "count": int(count),
            "speed": "STABLE"
        })

    return fallback


def get_forecast_tag_list(limit: int = 15):
    """Return normalized hashtag list for live monitoring using forecast sources."""
    return [item["hashtag"] for item in get_forecast_hashtags(limit=limit) if item.get("hashtag")]
