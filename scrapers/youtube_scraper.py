import calendar
import json
import os
import time
from datetime import datetime
import urllib.request
import html

import feedparser
import requests
from bs4 import BeautifulSoup
from flask import Flask

from config import database_config
from database.db import db
from database.models import YouTubeNews
from services.parsers import parse_ary_payload
from services.sources import record_error, record_ok

WINDOW_HISTORY_LENGTH = 4


def _resolve_snapshot_interval():
    raw_value = os.getenv("NEWS_SNAPSHOT_INTERVAL")
    try:
        return int(raw_value) if raw_value else 60 * 60
    except (TypeError, ValueError):
        return 60 * 60


DEFAULT_SNAPSHOT_INTERVAL = _resolve_snapshot_interval()


_storage_app = None


def _get_storage_app():
    """Lazily create a minimal Flask app for database access."""
    global _storage_app
    if _storage_app is not None:
        return _storage_app

    storage_app = Flask("youtube_storage")
    storage_app.config.update(database_config())

    db.init_app(storage_app)
    with storage_app.app_context():
        db.create_all(bind_key="youtube")

    _storage_app = storage_app
    return storage_app


def _parse_iso_timestamp(value: str):
    if not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


def _sanitize_html_content(value: str) -> str:
    if not value:
        return ""
    soup = BeautifulSoup(str(value), "html.parser")
    text = soup.get_text(" ", strip=True)
    text = html.unescape(text).replace("\xa0", " ").strip()
    return text


def _format_datetime_string(raw_value):
    if not raw_value:
        return None
    if isinstance(raw_value, datetime):
        return raw_value.isoformat()
    if isinstance(raw_value, time.struct_time):
        timestamp = calendar.timegm(raw_value)
        return datetime.utcfromtimestamp(timestamp).isoformat()
    if isinstance(raw_value, str):
        candidates = ["%d-%b-%Y", "%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S%z", "%Y-%m-%dT%H:%M:%S"]
        for fmt in candidates:
            try:
                parsed = datetime.strptime(raw_value, fmt)
                return parsed.isoformat()
            except ValueError:
                continue
        return raw_value
    return None


def _rotate_hourly_windows():
    """Shifts stored records to the next hourly bucket before inserting new data."""
    removed = (
        YouTubeNews.query.filter(YouTubeNews.window_index == WINDOW_HISTORY_LENGTH)
        .delete()
    )

    for index in range(WINDOW_HISTORY_LENGTH - 1, 0, -1):
        (
            YouTubeNews.query.filter(YouTubeNews.window_index == index)
            .update({YouTubeNews.window_index: index + 1}, synchronize_session=False)
        )

    return removed


def store_hourly_snapshot(records, snapshot_time=None):
    """Persists a snapshot of combined news into the most recent window."""
    app = _get_storage_app()
    snapshot_time = snapshot_time or datetime.utcnow()
    stored = 0
    records = records or []

    # Filter out invalid entries before we touch historical data.
    valid_records = [item for item in records if item.get("url")]
    if not valid_records:
        return 0, 0

    with app.app_context():
        removed = _rotate_hourly_windows()

        for item in valid_records:
            published_at = _parse_iso_timestamp(item.get("published_at"))
            record = YouTubeNews(
                window_index=1,
                captured_at=snapshot_time,
                url=item.get("url"),
                title=item.get("title", ""),
                description=item.get("description"),
                published_at=published_at,
                source=item.get("source", "unknown souce"),
            )
            db.session.add(record)
            stored += 1

        db.session.commit()

    return stored, removed


def get_youtube_news():
    API_KEY = os.getenv("YOUTUBE_NEWS_API_KEY") or os.getenv("YOUTUBE_API_KEY", "")
    url = "https://www.googleapis.com/youtube/v3/videos"
    params = {
        "part": "snippet,statistics",
        "chart": "mostPopular",
        "regionCode": "PK",
        "videoCategoryId": "25",
        "maxResults": 5,
        "key": API_KEY,
    }

    if not API_KEY:
        record_error("youtube_news", "YOUTUBE_API_KEY is not set")
        return []
    try:
        response = requests.get(url, params=params, timeout=15)
        response.raise_for_status()
        data = response.json()
        results = []

        for item in data.get("items", []):
            snippet = item["snippet"]
            desc_lines = snippet.get("description", "").splitlines()
            short_desc = " ".join(desc_lines[:3]).strip()

            results.append(
                {
                    "title": snippet.get("title"),
                    "description": short_desc,
                    "published_at": snippet.get("publishedAt"),
                    "url": f"https://youtube.com/watch?v={item['id']}",
                    "source": "YouTube Video",
                }
            )
        record_ok("youtube_news", len(results))
        return results
    except Exception as e:
        record_error("youtube_news", type(e).__name__)
        print(f"Error fetching YouTube data: {type(e).__name__}")
        return []


def get_ary_news(limit=5):
    """Fetches news from ARY News API with RSS fallback to keep the feed alive."""
    limit = max(1, min(limit, 10))
    api_url = "https://bk.arynews.tv/api/ReactApi/home/wp-json.php"
    api_params = {"cat": "pakistan", "count": limit, "page": 1}
    headers = {
        "User-Agent": "Mozilla/5.0 (compatible; PulseMonitor/1.0)",
        "Accept": "application/json",
    }

    results = []
    seen_urls = set()

    def add_record(title, description, url_value, published_at):
        if not title or not url_value or url_value in seen_urls:
            return
        seen_urls.add(url_value)
        clean_desc = _sanitize_html_content(description) or title.strip()
        results.append(
            {
                "title": title.strip(),
                "description": clean_desc,
                "published_at": _format_datetime_string(published_at),
                "url": url_value,
                "source": "ARY News",
            }
        )

    try:
        response = requests.get(api_url, params=api_params, headers=headers, timeout=10)
        response.raise_for_status()
        for item in parse_ary_payload(response.json()):
            add_record(item["title"], item["description"], item["url"], item["published_at"])
            if len(results) >= limit:
                break
        record_ok("ary_news_api", len(results))
    except Exception as exc:
        record_error("ary_news_api", exc)
        print(f"Error fetching ARY News API data: {exc}")

    if len(results) < limit:
        try:
            feed = feedparser.parse("https://arynews.tv/feed/")
            for entry in feed.entries:
                title = getattr(entry, "title", "").strip()
                summary = getattr(entry, "summary", "")
                link = getattr(entry, "link", None)
                published = getattr(entry, "published_parsed", None)
                add_record(title, summary, link, published)
                if len(results) >= limit:
                    break
        except Exception as exc:
            print(f"Error fetching ARY News RSS data: {exc}")

    return results[:limit]

def get_gnews_news():
    apikey = os.getenv("GNEWS_API_KEY", "")
    category = "nation"
    url = (
        f"https://gnews.io/api/v4/top-headlines?category={category}&lang=en&country=pk&max=5&apikey={apikey}"
    )

    if not apikey:
        record_error("gnews", "GNEWS_API_KEY is not set")
        return []
    try:
        with urllib.request.urlopen(url, timeout=15) as response:
            data = json.loads(response.read().decode("utf-8"))
            articles = data.get("articles", [])
            results = []

            for article in articles:
                results.append(
                    {
                        "title": article.get("title"),
                        "description": article.get("description"),
                        "published_at": article.get("publishedAt"),
                        "url": article.get("url"),
                        "source": "GNews Article",
                    }
                )
            record_ok("gnews", len(results))
            return results
    except Exception as e:
        record_error("gnews", type(e).__name__)
        print(f"Error fetching GNews data: {type(e).__name__}")
        return []


def main():
    interval_seconds = max(300, DEFAULT_SNAPSHOT_INTERVAL)

    while True:
        snapshot_started = datetime.utcnow()
        youtube_data = get_youtube_news()
        gnews_data = get_gnews_news()
        ary_data = get_ary_news()
        combined_records = list(youtube_data) + list(gnews_data)+ list(ary_data)

        stored_count, rotated_count = store_hourly_snapshot(combined_records, snapshot_started)

        print(
            "Snapshot complete: "
            f"{len(youtube_data)} YouTube items, {len(gnews_data)} GNews articles; "
            f"{stored_count} rows stored; {rotated_count} rows dropped from hour {WINDOW_HISTORY_LENGTH}."
            f" - ARY:     {len(ary_data)}\n"
        )
        print(f"Sleeping for {interval_seconds // 60} minutes...")

        try:
            time.sleep(interval_seconds)
        except KeyboardInterrupt:
            print("Scheduler stopped by user.")
            break


if __name__ == "__main__":
    main()