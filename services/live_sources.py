"""Collectors for free, open data sources + the time-series store behind live trends.

Every collector records its health in services.sources so /api/health/sources
can show exactly which source is working.
"""
import time
from datetime import datetime, timedelta

import feedparser

from config import env_int
from database.db import db
from database.models import SocialPost, TrendPoint
from services import gdelt as gdelt_client
from services import parsers
from services.sources import http_get, record_error, record_ok

RETENTION_DAYS = 7

GOOGLE_TRENDS_GEO = "PK"
BLUESKY_TRENDS_URL = "https://public.api.bsky.app/xrpc/app.bsky.unspecced.getTrends"
MASTODON_TRENDS_URL = "https://mastodon.social/api/v1/trends/tags"
REDDIT_RSS_URL = "https://www.reddit.com/r/pakistan/hot/.rss"
USGS_URL = "https://earthquake.usgs.gov/earthquakes/feed/v1.0/summary/4.5_day.geojson"
EONET_URL = "https://eonet.gsfc.nasa.gov/api/v3/events"
GDACS_EVENTS_URL = parsers.GDACS_EVENTS_URL

SOURCE_LABELS = {
    "x_volume": "X (Twitter) Pakistan - tweet volume",
    "x_rank": "X (Twitter) Pakistan - hourly rank",
    "google_trends": "Google Trends Pakistan",
    "bluesky": "Bluesky (global)",
    "mastodon": "Mastodon (global)",
    "reddit": "Reddit r/pakistan",
}


# ------------------------------------------------------------ storage layer
def store_points(source: str, items, captured_at=None) -> int:
    """Saves one snapshot. items: [{"topic", "volume", "rank", "link"}]."""
    captured_at = captured_at or datetime.utcnow().replace(microsecond=0)
    saved = 0
    for position, item in enumerate(items or [], start=1):
        topic = str(item.get("topic") or item.get("hashtag") or "").strip()[:200]
        if not topic:
            continue
        db.session.add(TrendPoint(
            source=source,
            topic=topic,
            volume=int(item.get("volume") or 0),
            rank=int(item.get("rank") or position),
            link=(item.get("link") or None),
            captured_at=captured_at,
        ))
        saved += 1
    if saved:
        db.session.commit()
    return saved


def prune_old_points(days: int = RETENTION_DAYS) -> int:
    cutoff = datetime.utcnow() - timedelta(days=days)
    removed = TrendPoint.query.filter(TrendPoint.captured_at < cutoff).delete(synchronize_session=False)
    db.session.commit()
    return removed


def repair_stored_topics() -> int:
    """One-off clean-up of topics saved while the scraper mis-read Urdu pages as Latin-1."""
    fixed = 0
    for point in TrendPoint.query.all():
        repaired = parsers.fix_mojibake(point.topic)
        if repaired != point.topic:
            point.topic = repaired[:200]
            fixed += 1
    if fixed:
        db.session.commit()
    return fixed


# --------------------------------------------------------------- collectors
def fetch_google_trends(geo: str = GOOGLE_TRENDS_GEO) -> list:
    response = http_get(parsers.GOOGLE_TRENDS_RSS, params={"geo": geo})
    return parsers.parse_google_trends_entries(feedparser.parse(response.content).entries)


def collect_google_trends() -> int:
    return store_points("google_trends", fetch_google_trends())


def collect_bluesky() -> int:
    payload = http_get(BLUESKY_TRENDS_URL, params={"limit": 15}).json()
    return store_points("bluesky", parsers.parse_bluesky_trends(payload))


def collect_mastodon() -> int:
    payload = http_get(MASTODON_TRENDS_URL, params={"limit": 15}).json()
    return store_points("mastodon", parsers.parse_mastodon_tags(payload))


def collect_reddit() -> int:
    response = http_get(REDDIT_RSS_URL, headers={"User-Agent": "PulseInt/1.0 (public trend monitor)"})
    feed = feedparser.parse(response.content)
    items = [
        {"topic": entry.get("title", ""), "rank": rank, "link": entry.get("link")}
        for rank, entry in enumerate(feed.entries[:15], start=1)
    ]
    return store_points("reddit", items)


def collect_gdelt_news() -> int:
    """Pakistani news seen by GDELT in the last 30 minutes, stored as posts.

    GDELT is polled at most once every 15 minutes; RSS already covers headlines.
    """
    from services.collector import extract_hashtags, link_city_from_text
    from services.sentiment import analyze_sentiment

    if gdelt_client.articles_are_fresh():
        return 0

    payload = gdelt_client.gdelt_get({
        "query": "sourcecountry:PK",
        "mode": "artlist",
        "format": "json",
        "timespan": "30min",
        "maxrecords": 50,
        "sort": "datedesc",
    }, timeout=25).json()
    gdelt_client.mark_articles_fetched()
    added = 0
    for article in parsers.parse_gdelt_articles(payload):
        title = article["title"][:500]
        if SocialPost.query.filter_by(text=title).first():
            continue
        db.session.add(SocialPost(
            source=f"GDELT · {article['domain']}"[:50],
            text=title,
            sentiment=analyze_sentiment(title),
            topic="Global News Index",
            city=link_city_from_text(title),
            hashtag=extract_hashtags(title),
            created_at=article["seen_at"] or datetime.utcnow(),
        ))
        added += 1
    if added:
        db.session.commit()
    return added


COLLECTORS = (
    ("google_trends", collect_google_trends),
    ("bluesky", collect_bluesky),
    ("mastodon", collect_mastodon),
    ("reddit", collect_reddit),
    ("gdelt_news", collect_gdelt_news),
)


def run_collectors_once() -> dict:
    """Runs every collector; one failing source never stops the others."""
    results = {}
    for name, collector in COLLECTORS:
        try:
            count = collector()
            record_ok(name, count)
            results[name] = count
        except Exception as error:  # noqa: BLE001 - a source outage must not kill the loop
            db.session.rollback()
            record_error(name, error)
            results[name] = f"error: {error}"
    try:
        prune_old_points()
    except Exception:  # noqa: BLE001
        db.session.rollback()
    return results


def run_live_sources_scheduler(app) -> None:
    interval = max(60, env_int("LIVE_SOURCES_INTERVAL", 300))
    print(f"⚡ [Live Sources] Worker active (every {interval}s).")
    while True:
        try:
            with app.app_context():
                results = run_collectors_once()
                print(f"🛰️ [Live Sources] {results}")
        except Exception as error:  # noqa: BLE001
            print(f"⚠️ [Live Sources] Error: {error}")
        time.sleep(interval)


# ------------------------------------------------ cached on-demand fetchers
_cache = {}


def _cached(key: str, ttl_seconds: int, loader):
    now = time.time()
    hit = _cache.get(key)
    if hit and now - hit[0] < ttl_seconds:
        return hit[1]
    try:
        value = loader()
        record_ok(key, len(value))
    except Exception as error:  # noqa: BLE001
        record_error(key, error)
        if hit:
            return hit[1]
        raise
    _cache[key] = (now, value)
    return value


def clear_cache() -> None:
    _cache.clear()


def gdelt_news_volume(timespan: str = "24h") -> list:
    def _load():
        payload = gdelt_client.gdelt_get({
            "query": "sourcecountry:PK",
            "mode": "timelinevolraw",
            "format": "json",
            "timespan": timespan,
        }, timeout=25).json()
        return parsers.parse_gdelt_timeline(payload)
    return _cached(f"gdelt_volume_{timespan}", gdelt_client.VOLUME_TTL_SECONDS, _load)


def world_earthquakes() -> list:
    return _cached("usgs_earthquakes", 300, lambda: parsers.parse_usgs_earthquakes(http_get(USGS_URL).json()))


def world_natural_events() -> list:
    return _cached("nasa_eonet", 900, lambda: parsers.parse_eonet_events(
        http_get(EONET_URL, params={"status": "open", "days": 7, "limit": 50}, timeout=25).json()
    ))


def world_disaster_alerts() -> list:
    return _cached("gdacs_alerts", 600, lambda: parsers.parse_gdacs_geojson(
        http_get(GDACS_EVENTS_URL, timeout=25).json()
    ))
