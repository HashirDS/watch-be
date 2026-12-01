"""Re-record the Presidential Watch fixtures from the live sources.

    python tests/fixtures/president/record.py

Every fixture in this folder came from this script. Each body is saved byte-for-byte
next to a .meta.json with the URL, HTTP status, content type and fetch time. Do not
edit fixtures by hand; re-run this instead.
"""
import json
import os
import re
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import requests

HERE = Path(__file__).resolve().parent
UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
# The query term is a test input only. The app takes every term from watch_phrase rows.
TEST_TERM = "president"

TARGETS = [
    ("app_search.xml", "https://www.app.com.pk/", {"feed": "rss2", "s": TEST_TERM}),
    ("app_feed.xml", "https://www.app.com.pk/feed/", None),
    ("express_feed.xml", "https://www.express.pk/feed/", None),
    ("dawn_home.xml", "https://www.dawn.com/feeds/home", None),
    ("radio_en_newslist_1.html", "https://www.radio.gov.pk/newslist/1", None),
    ("radio_ur_newslist_70.html", "https://urdu.radio.gov.pk/newslist/70", None),
    ("mastodon_tag_pakistan.json", "https://mastodon.social/api/v1/timelines/tag/pakistan", {"limit": 20}),
    ("gdelt_artlist.json", "https://api.gdeltproject.org/api/v2/doc/doc", {
        "query": f"{TEST_TERM} sourcecountry:PK", "mode": "artlist", "maxrecords": 25,
        "format": "json", "timespan": "1d", "sort": "datedesc",
    }),
]


SECRET_PARAMS = re.compile(r"(?i)\b(apikey|key|token)=[^&]+")


def save(name, response):
    (HERE / name).write_bytes(response.content)
    meta = {
        "url": SECRET_PARAMS.sub(r"\1=REDACTED", response.url),
        "status": response.status_code,
        "content_type": response.headers.get("Content-Type"),
        "etag": response.headers.get("ETag"),
        "last_modified": response.headers.get("Last-Modified"),
        "fetched_at": datetime.now(timezone.utc).isoformat(),
        "bytes": len(response.content),
    }
    (HERE / (name + ".meta.json")).write_text(json.dumps(meta, indent=2), encoding="utf-8")
    print(f"{name}: HTTP {response.status_code}, {len(response.content)} bytes, {meta['content_type']}")


def main(only=None):
    session = requests.Session()
    session.headers.update({"User-Agent": UA, "Accept-Language": "en-US,en;q=0.9"})
    for name, url, params in TARGETS:
        if only and name not in only:
            continue
        try:
            save(name, session.get(url, params=params, timeout=30))
        except requests.RequestException as error:
            print(f"{name}: FAILED {error}")
        time.sleep(7)  # also keeps GDELT calls >5 s apart


def record_keyed(only=None):
    """One live call each to the key-gated sources. Keys come from .env and are redacted."""
    from dotenv import load_dotenv

    load_dotenv(HERE.parents[2] / ".env")
    session = requests.Session()
    session.headers.update({"User-Agent": UA})
    gnews_key = os.getenv("GNEWS_API_KEY", "")
    if gnews_key and (not only or "gnews_search.json" in only):
        save("gnews_search.json", session.get("https://gnews.io/api/v4/search", params={
            "q": f'"{TEST_TERM}"', "lang": "en", "country": "pk", "in": "title,description,content",
            "max": 10, "sortby": "publishedAt", "apikey": gnews_key,
        }, timeout=30))
    yt_key = os.getenv("YOUTUBE_API_KEY", "")
    if yt_key and (not only or "youtube_search.json" in only):
        after = (datetime.now(timezone.utc) - timedelta(days=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
        save("youtube_search.json", session.get("https://www.googleapis.com/youtube/v3/search", params={
            "part": "snippet", "q": TEST_TERM, "type": "video", "order": "date", "publishedAfter": after,
            "regionCode": "PK", "relevanceLanguage": "en", "maxResults": 25, "key": yt_key,
        }, timeout=30))


def record_gdelt_throttle():
    """Two GDELT calls one second apart, to capture GDELT's real throttle reply."""
    params = dict(TARGETS[-1][2])
    session = requests.Session()
    session.headers.update({"User-Agent": UA})
    session.get(TARGETS[-1][1], params=params, timeout=30)
    time.sleep(1)
    save("gdelt_throttle_probe.txt", session.get(TARGETS[-1][1], params=params, timeout=30))


def feed_fixture_name(name):
    return "feed_" + "".join(ch.lower() if ch.isalnum() else "_" for ch in name).strip("_") + ".xml"


def record_feeds():
    """Every feed in services.president.connectors.feeds.NEWS_FEEDS."""
    sys.path.insert(0, str(HERE.parents[2]))
    from services.president.connectors.feeds import INTERNATIONAL_FEEDS, NEWS_FEEDS

    session = requests.Session()
    session.headers.update({"User-Agent": UA, "Accept-Language": "en-US,en;q=0.9"})
    for name, url, *_rest in list(NEWS_FEEDS) + list(INTERNATIONAL_FEEDS):
        if "--all" not in sys.argv and (HERE / feed_fixture_name(name)).exists():
            continue  # keep existing recordings unless --all is given
        try:
            save(feed_fixture_name(name), session.get(url, timeout=30))
        except requests.RequestException as error:
            print(f"{name}: FAILED {error}")
        time.sleep(1)


def record_social():
    """Bluesky public post search, and YouTube statistics for the recorded search's videos."""
    from dotenv import load_dotenv

    load_dotenv(HERE.parents[2] / ".env")
    session = requests.Session()
    session.headers.update({"User-Agent": UA})
    save("bluesky_search.json", session.get("https://api.bsky.app/xrpc/app.bsky.feed.searchPosts",
                                            params={"q": '"Asif Ali Zardari"', "limit": 50, "sort": "latest"}, timeout=30))
    key = os.getenv("YOUTUBE_API_KEY", "")
    if key:
        ids = [i["id"]["videoId"] for i in json.loads((HERE / "youtube_search.json").read_text(encoding="utf-8"))["items"]]
        save("youtube_stats.json", session.get("https://www.googleapis.com/youtube/v3/videos",
                                               params={"part": "statistics", "id": ",".join(ids), "key": key}, timeout=30))


if __name__ == "__main__":
    args = set(sys.argv[1:])
    if "--social" in args:
        record_social()
    elif "--feeds" in args:
        record_feeds()
    elif "--keyed" in args:
        record_keyed(args - {"--keyed"} or None)
    elif "--gdelt-throttle" in args:
        record_gdelt_throttle()
    else:
        main(args or None)
