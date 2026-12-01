import os
import re
import feedparser
from googleapiclient.discovery import build
from collections import Counter
from database.db import db
from database.models import TrendingTrend, SocialPost
from services.collector import update_trending_keywords
from services.metadata import sync_metadata
from config import speed_for_volume, trend_volatile_volume

# PRO TIP: Keep your real keys in a .env file
YOUTUBE_API_KEY = os.getenv("YOUTUBE_API_KEY", "")

def fetch_youtube_pak_trends():
    """Real-time YouTube popularity in Pakistan."""
    if not YOUTUBE_API_KEY:
        return []
    try:
        youtube = build('youtube', 'v3', developerKey=YOUTUBE_API_KEY)
        request = youtube.videos().list(
            part="snippet,statistics",
            chart="mostPopular",
            regionCode="PK",
            maxResults=10
        )
        response = request.execute()
        return [item['snippet']['title'] for item in response['items']]
    except Exception as e:
        print(f"⚠️ YT API Note: {e} (Falling back to News frequency)")
        return []

def fetch_google_search_trends():
    """Trending searches in Pakistan (Google's current RSS feed)."""
    try:
        from services.live_sources import fetch_google_trends
        return [item["topic"] for item in fetch_google_trends("PK")[:15]]
    except Exception as e:
        print(f"⚠️ Google Trends Note: {e}")
        return []

def update_trending_dashboard(app):
    """The 'Master Merge' logic to find the top 15 trends"""
    with app.app_context():
        print("🧠 Analyzing Multi-Source Trends for Pakistan...")
        
        live_entries = sync_metadata.get("live_hashtag_entries") or []
        live_volume_map = sync_metadata.get("live_hashtag_volumes") or {}

        def _parse_label(label: str) -> int:
            if not label:
                return 0
            cleaned = label.strip().upper().replace(',', '')
            if not cleaned:
                return 0
            multiplier = 1
            if cleaned.endswith('K'):
                multiplier = 1_000
                cleaned = cleaned[:-1]
            elif cleaned.endswith('M'):
                multiplier = 1_000_000
                cleaned = cleaned[:-1]
            try:
                value = float(cleaned)
            except ValueError:
                return 0
            return int(value * multiplier)

        def _resolve_volume(entry: dict) -> int:
            volume = entry.get("volume")
            if isinstance(volume, (int, float)) and volume > 0:
                return int(volume)
            label = entry.get("label")
            return _parse_label(label)

        _speed_for_volume = speed_for_volume

        if live_entries:
            db.session.query(TrendingTrend).delete()

            inserted = 0
            for entry in live_entries[:15]:
                hashtag = entry.get("hashtag")
                if not hashtag:
                    continue
                volume = _resolve_volume(entry)
                count_value = max(int(volume or 0), 0)
                speed_status = _speed_for_volume(count_value)

                db.session.add(TrendingTrend(
                    topic=hashtag[:100],
                    count=count_value,
                    speed=speed_status
                ))
                inserted += 1

            db.session.commit()
            print(f"🏷️ Dashboard synced using live X volume data ({inserted} entries).")
            return

        scores = Counter()

        def _to_hashtag(value: str) -> str:
            if not value:
                return ""
            simplified = re.sub(r"\W+", "", value.strip())
            if not simplified or simplified.isdigit():
                return ""
            return f"#{simplified}"

        # Source 1: YouTube (High Impact)
        yt_trends = fetch_youtube_pak_trends()
        for title in yt_trends:
            tag = _to_hashtag(title[:40])
            if tag:
                scores[tag] += 6

        # Source 2: Google Trends (High Intent)
        g_trends = fetch_google_search_trends()
        for topic in g_trends:
            tag = _to_hashtag(topic)
            if tag:
                scores[tag] += 5

        # Source 3: Local News Buzz (Internal Database)
        # We look at what your collector.py has been busy saving
        recent_news = SocialPost.query.order_by(SocialPost.created_at.desc()).limit(100).all()
        for post in recent_news:
            if post.hashtag:
                for tag in post.hashtag.split(','):
                    normalized = _to_hashtag(tag)
                    if normalized:
                        scores[normalized] += 8

        # Source 4: Named Entities / Keywords
        try:
            keyword_pairs = update_trending_keywords(app) or []
        except Exception as err:
            print(f"⚠️ Keyword merge skipped: {err}")
            keyword_pairs = []

        for word, freq in keyword_pairs:
            normalized = _to_hashtag(word)
            if normalized:
                boost = max(freq * 12, 12)
                scores[normalized] += boost

        # CLEAR AND REFRESH
        db.session.query(TrendingTrend).delete()
        
        # Get Top 15
        final_list = scores.most_common(15)
        for topic, weight in final_list:
            # Determining "Speed" based on real-time weight
            override_volume = int(live_volume_map.get(topic) or 0)
            count_value = override_volume if override_volume > 0 else int(weight * 1000)
            speed_status = "VOLATILE" if (override_volume and override_volume >= trend_volatile_volume()) or weight > 15 else "STABLE"

            trend_entry = TrendingTrend(
                topic=topic[:100],
                count=count_value,
                speed=speed_status
            )
            db.session.add(trend_entry)

        db.session.commit()
        print(f"🚀 Dashboard Synced with {len(final_list)} Live Trends.")