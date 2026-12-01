import os
import re
import requests
import feedparser
from bs4 import BeautifulSoup
from collections import Counter
from database.db import db
from database.models import SocialPost, TrendingTrend
from config import speed_for_volume
from .sentiment import analyze_sentiment
from .metadata import sync_metadata
from .parsers import clean_hashtag, looks_like_html
from .sources import http_get, record_error, record_ok

# Set your token here or use os.getenv("APIFY_TOKEN")
APIFY_TOKEN = os.getenv("APIFY_TOKEN", "")

# Current RSS endpoints (Nov 2026). Bare /rss paths on Tribune, The Nation and
# The News now return HTML homepages, so we use the feeds that still emit XML.
NEWS_RSS_FEEDS = [
    {"name": "Dawn News", "url": "https://www.dawn.com/feeds/home"},
    {"name": "ARY News", "url": "https://arynews.tv/feed/"},
    {"name": "The Express Tribune", "url": "https://tribune.com.pk/feed/home"},
    {"name": "Geo News", "url": "https://www.geo.tv/rss/1/1"},
    {"name": "The Nation", "url": "https://www.nation.com.pk/rss/latest"},
    {"name": "Business Recorder", "url": "https://www.brecorder.com/feeds/latest-news"},
    {"name": "ProPakistani", "url": "https://propakistani.pk/feed/"},
    {"name": "The News International", "url": "https://www.thenews.com.pk/rss/1/1"},
]

# --- CITY DETECTION ---
CITY_COORDS = {
    "Karachi": {"lat": 24.86, "lon": 67.00, "province": "Sindh"},
    "Lahore": {"lat": 31.52, "lon": 74.35, "province": "Punjab"},
    "Islamabad": {"lat": 33.68, "lon": 73.04, "province": "ICT"},
    "Rawalpindi": {"lat": 33.60, "lon": 73.05, "province": "Punjab"},
    "Peshawar": {"lat": 34.01, "lon": 71.52, "province": "KPK"},
    "Quetta": {"lat": 30.17, "lon": 66.99, "province": "Balochistan"},
    "Faisalabad": {"lat": 31.42, "lon": 73.08, "province": "Punjab"},
    "Multan": {"lat": 30.16, "lon": 71.52, "province": "Punjab"},
    "Hyderabad": {"lat": 25.39, "lon": 68.37, "province": "Sindh"},
    "Gujranwala": {"lat": 32.16, "lon": 74.19, "province": "Punjab"},
    "Sialkot": {"lat": 32.49, "lon": 74.52, "province": "Punjab"},
    "Muzaffarabad": {"lat": 34.37, "lon": 73.47, "province": "AJK"},
    "Gilgit": {"lat": 35.92, "lon": 74.31, "province": "GB"},
    "Gwadar": {"lat": 25.13, "lon": 62.32, "province": "Balochistan"},
}

# A province name maps to its capital so regional headlines still land on the map.
CITY_KEYWORDS = {
    "Karachi": ["Karachi", "Sindh"],
    "Lahore": ["Lahore", "Punjab"],
    "Islamabad": ["Islamabad"],
    "Rawalpindi": ["Rawalpindi", "Pindi", "Adiala"],
    "Peshawar": ["Peshawar", "KPK", "KP", "Khyber Pakhtunkhwa"],
    "Quetta": ["Quetta", "Balochistan"],
    "Faisalabad": ["Faisalabad"],
    "Multan": ["Multan"],
    "Hyderabad": ["Hyderabad"],
    "Gujranwala": ["Gujranwala"],
    "Sialkot": ["Sialkot"],
    "Muzaffarabad": ["Muzaffarabad", "AJK", "Azad Kashmir"],
    "Gilgit": ["Gilgit", "Gilgit-Baltistan"],
    "Gwadar": ["Gwadar"],
}
# Specific city names are checked before province names.
_CITY_PATTERNS = sorted(
    (
        (re.compile(r"(?<!\w)" + re.escape(keyword) + r"(?!\w)", re.IGNORECASE), city, index)
        for city, keywords in CITY_KEYWORDS.items()
        for index, keyword in enumerate(keywords)
    ),
    key=lambda entry: entry[2],
)


def link_city_from_text(text):
    """Returns the Pakistani city named in the text, or None when no place is mentioned."""
    if not text:
        return None
    for pattern, city, _ in _CITY_PATTERNS:
        if pattern.search(text):
            return city
    return None

def extract_hashtags(text):
    if not text: return ""
    tags = re.findall(r"#(\w+)", text)
    return ",".join(tags)

def fetch_pakistan_hashtags():
    """Current Pakistan hashtags: live scrape results first, then our own recent posts."""
    live = [tag for tag in (sync_metadata.get("live_hashtags") or []) if tag]
    if live:
        return list(live)

    tag_counter = Counter()
    recent_posts = (
        SocialPost.query.filter(SocialPost.hashtag.isnot(None), SocialPost.hashtag != "")
        .order_by(SocialPost.id.desc())
        .limit(100)
        .all()
    )
    for post in recent_posts:
        for raw in (post.hashtag or "").split(','):
            tag = clean_hashtag(raw)
            if tag:
                tag_counter[tag] += 1
    return [tag for tag, _ in tag_counter.most_common(15)]

def update_trending_keywords(app):
    """Extracts top keywords from the database"""
    with app.app_context():
        recent_posts = SocialPost.query.order_by(SocialPost.id.desc()).limit(100).all()
        text_corpus = " ".join([post.text for post in recent_posts])
        words = re.findall(r'\b[A-Z]\w+\b', text_corpus)
        stop_words = {'News', 'Pakistan', 'Latest', 'Breaking', 'Update', 'Video', 'Live'}
        keywords = [word for word in words if word not in stop_words and len(word) > 3]
        top_keywords = Counter(keywords).most_common(10)
        print(f"🔥 Top Trending Keywords: {top_keywords}")
        return top_keywords

def sync_all_data(app):
    with app.app_context():
        print("🚀 Starting 2026 Enhanced Live Sync for Pakistan...")
        
        # 1. GOOGLE TRENDS (Pakistan)
        try:
            from services.live_sources import fetch_google_trends
            for item in fetch_google_trends("PK"):
                topic = item["topic"][:100]
                traffic_count = item["volume"] or 100
                trend = TrendingTrend.query.filter_by(topic=topic).first()
                if not trend:
                    db.session.add(TrendingTrend(topic=topic, count=traffic_count, speed=speed_for_volume(traffic_count)))
                else:
                    trend.count = traffic_count
            db.session.commit()
        except Exception as e:
            db.session.rollback()
            print(f"❌ Google Trends Error: {e}")

        # 2. ENHANCED PAKISTAN NEWS SOURCES (RSS)
        for source in NEWS_RSS_FEEDS:
            try:
                response = http_get(source["url"], timeout=20)
                if looks_like_html(response.content):
                    record_error(f"rss:{source['name']}", "feed URL returned HTML instead of RSS")
                    continue
                feed = feedparser.parse(response.content)
                if feed.entries:
                    record_ok(f"rss:{source['name']}", len(feed.entries))
                else:
                    record_error(f"rss:{source['name']}", getattr(feed, "bozo_exception", None) or "feed returned no entries")
                added = False
                for entry in feed.entries[:10]:
                    if not SocialPost.query.filter_by(text=entry.title).first():
                        sentiment_label = analyze_sentiment(entry.title)
                        tags = extract_hashtags(entry.title)
                        
                        # NEW: Assign city based on headline text
                        detected_city = link_city_from_text(entry.title)
                        
                        db.session.add(SocialPost(
                            source=source["name"],
                            text=entry.title,
                            sentiment=sentiment_label,
                            topic="General News",
                            city=detected_city, # This fixes the map!
                            hashtag=tags
                        ))
                        added = True
                if added:
                    db.session.commit()
            except Exception as e:
                db.session.rollback()
                print(f"❌ RSS Error ({source['name']}): {e}")
                record_error(f"rss:{source['name']}", e)

        # 3. FACEBOOK (Apify API)
        if APIFY_TOKEN:
            fb_url = "https://api.apify.com/v2/acts/apify~facebook-posts-scraper/run-sync-get-dataset-items"
            payload = {
                "startUrls": [{"url": "https://www.facebook.com/GeoNewsOfficial"}],
                "resultsLimit": 15
            }
            try:
                res = requests.post(fb_url, json=payload, timeout=90, headers={"Authorization": f"Bearer {APIFY_TOKEN}"})
                if res.status_code in [200, 201]:
                    for item in res.json():
                        raw_text = item.get("text", "")
                        if raw_text and not SocialPost.query.filter_by(text=raw_text[:500]).first():
                            db.session.add(SocialPost(
                                source="Facebook",
                                text=raw_text[:500],
                                sentiment=analyze_sentiment(raw_text),
                                topic="Social Media",
                                city=link_city_from_text(raw_text), # City support for FB
                                hashtag=extract_hashtags(raw_text)
                            ))
                    db.session.commit()
            except Exception as e:
                db.session.rollback()
                print(f"⚠️ Apify Facebook Error: {e}")

        # 4. Final Processing: Live Hashtags already handled by scheduler

        print(f"✅ Sync Complete. Total Database entries: {SocialPost.query.count()}")