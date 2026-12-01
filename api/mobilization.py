import re
from flask import Blueprint, jsonify
from database.models import SocialPost, TrendingTrend, db
from sqlalchemy import desc
from datetime import datetime

mobilization_bp = Blueprint('mobilization_bp', __name__)

# Real-world Urdu/Roman Urdu coordination keywords
MOB_PATTERNS = [
    r"(پہنچو|چلو|احتجاج|دھرنا|نکلو|بند|جام)", # Urdu keywords
    r"(pohancho|chalo|niklo|protest|dharna|block|jam|gather|meet)", # Roman Urdu/English
]

@mobilization_bp.route('/mobilization-signals', methods=['GET'])
def get_mobilization_data():
    try:
        # 1. GET ACTUAL TRENDS (This is where your 324k mentions live)
        # We fetch top 5 trends to calculate meeting probabilities
        real_trends = TrendingTrend.query.order_by(desc(TrendingTrend.count)).limit(5).all()
        
        meeting_points = []
        temporal = []
        
        for trend in real_trends:
            count = trend.count if trend.count else 0
            # Logic: If a hashtag contains a mobilization keyword, it's a "Meeting Point"
            is_mob_trend = any(re.search(p, trend.topic, re.IGNORECASE) for p in MOB_PATTERNS)
            
            # Probability based on volume (e.g., 324k = 98%)
            prob = min(int(count / 3000), 99) if is_mob_trend else min(int(count / 10000), 40)
            
            meeting_points.append({
                "location": trend.topic, # The hashtag itself is the signal
                "probability": prob,
                "estimatedCrowd": f"{int(count/50):,}+",
                "risk": "critical" if prob > 80 else "high" if prob > 50 else "medium"
            })
            
            # Use real volume for the bar graph
            temporal.append({
                "time": trend.topic[:8] + "..",
                "mentions": count
            })

        # 2. SCAN SOCIAL POSTS FOR SPECIFIC CALLS TO ACTION
        # This matches specific text posts if they exist in your DB
        recent_posts = SocialPost.query.order_by(desc(SocialPost.id)).limit(100).all()
        signals = []
        
        for post in recent_posts:
            content = getattr(post, 'content', getattr(post, 'text', ""))
            if any(re.search(p, str(content), re.IGNORECASE) for p in MOB_PATTERNS):
                signals.append({
                    "id": post.id,
                    "phrase": content[:80] + "...",
                    "location": "Pakistan (Regional)",
                    "platform": getattr(post, 'platform', "X"),
                    "time": "LIVE",
                    "risk": "critical"
                })

        return jsonify({
            "signals": signals[:5],
            "meetingPoints": meeting_points if meeting_points else [{"location": "No Active Signals", "probability": 0}],
            "temporal": temporal,
            "peakTime": "Active Now"
        })
        
    except Exception as e:
        print(f"❌ Real Data Error: {str(e)}")
        return jsonify({"error": str(e)}), 500