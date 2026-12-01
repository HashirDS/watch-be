import time
from datetime import datetime

from database.db import db
from database.models import TrendingTrend
from services.live_sources import store_points
from services.metadata import persist_metadata, sync_metadata
from services.parsers import clean_hashtag, format_volume, parse_twitter_trending_html, parse_volume
from services.sources import http_get, record_error, record_ok

TRENDS_URL = "https://www.twitter-trending.com/pakistan/statistics"
SOURCE_NAME = "x_volume"

# Kept for backwards compatibility with older imports.
_clean_hashtag = clean_hashtag
_parse_volume = parse_volume


def _fallback_entries():
    entries = []
    query = (
        TrendingTrend.query.filter(TrendingTrend.topic.isnot(None))
        .order_by(TrendingTrend.count.desc())
        .limit(15)
    )
    for entry in query.all():
        tag = clean_hashtag(entry.topic)
        if not tag:
            continue
        volume = int(entry.count or 0)
        entries.append({
            "hashtag": tag,
            "volume": volume,
            "label": format_volume(volume),
            "source": "TrendingTrend",
        })
    return entries


def apply_live_entries(entries) -> None:
    """Publishes the hashtag list that the dashboard endpoints read."""
    limited = list(entries or [])[:15]
    sync_metadata["live_hashtags"] = [item["hashtag"] for item in limited]
    sync_metadata["live_hashtag_entries"] = limited
    sync_metadata["live_hashtag_volumes"] = {
        item["hashtag"]: item["volume"] for item in limited if item.get("volume")
    }
    sync_metadata["live_hashtags_refreshed_at"] = datetime.utcnow().isoformat()
    persist_metadata()


def sync_trends24_data(app):
    """Pulls Pakistan hashtag volumes from twitter-trending.com (every 5 minutes)."""
    with app.app_context():
        print("🌐 [X Volume] Syncing Pakistan hashtag volumes...")
        try:
            response = http_get(TRENDS_URL)
            live_entries = parse_twitter_trending_html(response.text, limit=15)
        except Exception as error:  # noqa: BLE001
            record_error(SOURCE_NAME, error)
            print(f"❌ [X Volume] Sync Error: {error}")
            return

        record_ok(SOURCE_NAME, len(live_entries))
        if live_entries:
            try:
                store_points(SOURCE_NAME, [
                    {"topic": item["hashtag"], "volume": item["volume"], "rank": rank}
                    for rank, item in enumerate(live_entries, start=1)
                ])
            except Exception as error:  # noqa: BLE001
                db.session.rollback()
                print(f"⚠️ [X Volume] Could not store time series: {error}")
        else:
            print("⚠️ [X Volume] No hashtags on page; using last known trends.")
            live_entries = _fallback_entries()

        apply_live_entries(live_entries)
        if live_entries:
            preview = [f"{item['hashtag']} ({item['label']})" for item in live_entries[:5]]
            print(f"🏷️ Live Hashtags Pulled: {preview}")


def run_trends_scheduler(app):
    print("⚡ [Scheduler] X Volume Worker Active.")
    while True:
        sync_trends24_data(app)
        time.sleep(300)
