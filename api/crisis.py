from flask import Blueprint, jsonify
from database.models import SocialPost, TrendingTrend, SentimentSnapshot
from database.db import db
from sqlalchemy import func
from datetime import datetime
from config import trend_fast_volume, trend_volatile_volume
import feedparser

crisis_bp = Blueprint('crisis_bp', __name__)

# --- CONFIGURATION: THREAT DETECTION KEYWORDS ---
KEYWORDS_CRITICAL = ['blast', 'attack', 'protest', 'emergency', 'strike', 'killed', 'clash', 'shutdown', 'alert']
KEYWORDS_HIGH = ['inflation', 'proceedings', 'court', 'suspended', 'delay', 'parliament', 'economic']

def get_live_pakistan_news():
    """Fetches and categorizes real-time news from Pakistan's top wires"""
    feeds = [
        'https://www.dawn.com/feeds/home',
        'https://tribune.com.pk/pakistan/feed'
    ]
    news_items = []
    for url in feeds:
        try:
            feed = feedparser.parse(url)
            # Take the top 4 most recent news items per feed
            for entry in feed.entries[:4]:
                title_lower = entry.title.lower()
                
                # --- AUTO-NLP SEVERITY ENGINE ---
                severity = "medium"
                if any(k in title_lower for k in KEYWORDS_CRITICAL):
                    severity = "critical"
                elif any(k in title_lower for k in KEYWORDS_HIGH):
                    severity = "high"

                news_items.append({
                    "title": entry.title,
                    "severity": severity,
                    "source": "Dawn/Tribune Wire",
                    "time": datetime.now().strftime("%H:%M")
                })
        except Exception as e:
            print(f"⚠️ RSS Fetch Error: {e}")
    return news_items

@crisis_bp.route('/crisis-feed', methods=['GET'])
def get_crisis_feed():
    try:
        # 1. LIVE DATA INGESTION
        live_news = get_live_pakistan_news()

        # 2. REAL-TIME DB METRICS
        total = SocialPost.query.count()
        pos = SocialPost.query.filter_by(sentiment='positive').count()
        neu = SocialPost.query.filter_by(sentiment='neutral').count()
        
        # Calculate Stability Index
        stability_score = int(((pos + (neu * 0.5)) / total) * 100) if total else 0

        # 3. SENTIMENT HISTORY (Last 10 Snapshots)
        history = SentimentSnapshot.query.order_by(SentimentSnapshot.timestamp.desc()).limit(10).all()
        chart_data = [
            {"time": h.timestamp.strftime("%H:%M"), "val": h.positive} 
            for h in reversed(history)
        ]

        # 4. CONSOLIDATED INCIDENT STREAM
        incidents = []
        
        # Add News as Incidents
        for idx, news in enumerate(live_news):
            incidents.append({
                "id": f"news-{idx}",
                "type": "National News Wire",
                "location": "Pakistan (General)",
                "time": news['time'],
                "status": "active" if news['severity'] == "critical" else "monitoring",
                "severity": news['severity'],
                "desc": news['title']
            })

        # Add Trend Spikes from DB
        surge_floor = trend_fast_volume()
        surge_critical = trend_volatile_volume()
        top_trends = TrendingTrend.query.filter(TrendingTrend.count >= surge_floor).order_by(TrendingTrend.count.desc()).limit(3).all()
        for t in top_trends:
            incidents.append({
                "id": f"trend-{t.id}",
                "type": "Digital Surge",
                "location": "Social Media Cluster",
                "time": datetime.now().strftime("%H:%M"),
                "status": "active" if (t.count or 0) >= surge_critical else "monitoring",
                "severity": "critical" if (t.count or 0) >= surge_critical * 2 else "high",
                "desc": f"Intelligence Alert: Topic '{t.topic}' volume spike detected. Traffic: {int(t.count or 0):,} mentions."
            })

        # 5. FINAL RESPONSE
        return jsonify({
            "lastSync": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "stats": {
                "stability": f"{stability_score}%",
                "active_threats": len([i for i in incidents if i['severity'] == 'critical']),
                "rumors_count": 0,
                "public_trust": max(stability_score - 8, 0)
            },
            "incidents": incidents,
            "sentimentData": chart_data,
            # No rumour-verification source is connected yet, so nothing is invented here.
            "rumors": []
        })
    except Exception as e:
        return jsonify({"error": str(e)}), 500