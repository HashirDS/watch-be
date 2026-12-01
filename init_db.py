# backend/init_db.py
import os

from flask import Flask

from config import database_config
from database.db import db
from database.models import SocialPost, TrendingTrend, YouTubeNews, TrendPoint, TrendRank, User  # noqa: F401

def setup_database():
    app = Flask(__name__)
    app.config.update(database_config())
    
    db.init_app(app)
    
    with app.app_context():
        db.create_all()
        print("✅ Databases created: 'social_analysis.db' and 'youtube_analysis.db'.")

if __name__ == "__main__":
    setup_database()