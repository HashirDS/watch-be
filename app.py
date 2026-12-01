import os
import time
import threading
from dotenv import load_dotenv

load_dotenv()

from datetime import datetime
from flask import Flask, g, jsonify
from flask_cors import CORS
from flask_socketio import SocketIO

from config import cors_origins, database_config, env_bool
from database.db import db, setup_sqlite
from database.schema import migrate, upgrade_schema
from database.models import SocialPost, TrendingTrend, SentimentSnapshot

# Service Imports
from services.collector import sync_all_data
from services.trends_manager import update_trending_dashboard
from services.metadata import persist_metadata, restore_metadata, sync_metadata
from services.live_sources import repair_stored_topics, run_live_sources_scheduler
from services.trend_analytics import detect_spikes
from scrapers.trendscrapping import run_trends_scheduler
from scrapers.twitter_updated_scrap import run_trendrank_scheduler

# BLUEPRINT IMPORTS
from api.auth import auth_bp, auth_required, ensure_admin_user, init_auth, verify_token
from api.analysis import analysis_bp
from api.crisis import crisis_bp
from api.live import live_bp
from api.mobilization import mobilization_bp
from api.reports import reports_bp
from api.world_monitor import world_monitor_bp

from scrapers.youtube_scraper import (
    get_youtube_news,
    get_gnews_news,
    get_ary_news,
    store_hourly_snapshot,
    DEFAULT_SNAPSHOT_INTERVAL,
)

# Socket.IO is created once; allowed origins are applied in create_app().
socketio = SocketIO()
_workers_started = False
_workers_lock = threading.Lock()


@socketio.on('connect')
def _socket_connect(auth=None):
    """Only signed-in dashboards may receive live events."""
    if not auth_required():
        return True
    token = (auth or {}).get('token') if isinstance(auth, dict) else None
    return verify_token(token) is not None


# --- BACKGROUND SCHEDULERS ---

def build_spike_alerts(existing_alerts, total_alerts, high_volume_total, spikes, now=None):
    """Merges freshly detected spikes into the rolling alert list (newest first, max 15).

    Returns (alerts, total_alerts, high_volume_total, alerts_to_broadcast).
    """
    now = now or datetime.now()
    alerts = list(existing_alerts)
    broadcast = []
    for spike in spikes:
        alert = {
            "time": now.strftime("%I:%M %p"),
            "level": spike["level"],
            "title": f"Trend Spike: {spike['topic']}",
            "subtext": spike["reason"],
            "topic": spike["topic"],
            "volume": spike["volume"],
        }
        previous = next((a for a in alerts if a.get("title") == alert["title"]), None)
        if previous is not None:
            alerts.remove(previous)
            alerts.insert(0, alert)
            # Re-broadcast only when the situation changed, not every minute.
            if previous.get("subtext") != alert["subtext"]:
                broadcast.append(alert)
            continue
        alerts.insert(0, alert)
        total_alerts += 1
        if alert["level"] == "HIGH":
            high_volume_total += 1
        broadcast.append(alert)
    return alerts[:15], total_alerts, high_volume_total, broadcast


def run_spike_detector(app):
    print("🔍 [Detector] Spike Monitoring Active.")
    while True:
        try:
            with app.app_context():
                alerts, total, high_total, broadcast = build_spike_alerts(
                    sync_metadata.get("spike_alerts", []),
                    sync_metadata.get("spike_alert_total", 0),
                    sync_metadata.get("high_volume_total", 0),
                    detect_spikes(),
                )
                sync_metadata["spike_alerts"] = alerts
                sync_metadata["spike_alert_total"] = total
                sync_metadata["high_volume_total"] = high_total
                persist_metadata()
                for alert in broadcast:
                    socketio.emit('new_spike', alert)
            time.sleep(60)
        except Exception as e:
            print(f"⚠️ [Detector] Error: {e}")
            time.sleep(10)

def run_full_sync(app):
    while True:
        try:
            with app.app_context():
                print("🔄 [Sync] News Cycle Started...")
                sync_all_data(app)
                update_trending_dashboard(app)

                pos = SocialPost.query.filter_by(sentiment='positive').count()
                neu = SocialPost.query.filter_by(sentiment='neutral').count()
                neg = SocialPost.query.filter_by(sentiment='negative').count()
                db.session.add(SentimentSnapshot(positive=pos, neutral=neu, negative=neg))
                db.session.commit()

                sync_metadata["last_updated"] = datetime.now().strftime("%b %d, %Y - %H:%M")
                socketio.emit('data_refreshed', {"at": datetime.utcnow().isoformat() + "Z"})
            time.sleep(900)
        except Exception as e:
            print(f"❌ [Sync] Error: {e}")
            time.sleep(60)

def run_news_snapshotter():
    while True:
        try:
            snapshot_started = datetime.utcnow()
            youtube_data = get_youtube_news()
            gnews_data = get_gnews_news()
            ary_data = get_ary_news()
            combined_records = list(youtube_data) + list(gnews_data) + list(ary_data)
            stored_count, rotated_count = store_hourly_snapshot(combined_records, snapshot_started)
            print(
                "📰 [YouTube/GNews/ARY] Snapshot complete: "
                f"{len(youtube_data)} YouTube, {len(gnews_data)} GNews, {len(ary_data)} ARY; "
                f"{stored_count} rows stored; {rotated_count} dropped."
            )
            sleep_window = max(300, DEFAULT_SNAPSHOT_INTERVAL)
            time.sleep(sleep_window)
        except Exception as e:
            print(f"⚠️ [YouTube/GNews] Error: {e}")
            time.sleep(60)

# --- APP FACTORY ---

def create_app(start_workers=None):
    app = Flask(__name__)
    app.config.update(database_config())
    app.config['MAX_CONTENT_LENGTH'] = 10 * 1024 * 1024

    origins = cors_origins()
    CORS(app, resources={r"/api/*": {"origins": origins}})
    db.init_app(app)
    migrate.init_app(app, db)
    # SOCKETIO_ASYNC_MODE=threading under gunicorn gthread (Docker); unset = auto-detect.
    socketio.init_app(app, cors_allowed_origins=origins, async_mode=os.getenv("SOCKETIO_ASYNC_MODE") or None)
    setup_sqlite(app)
    init_auth(app)

    upgrade_schema(app)
    with app.app_context():
        restore_metadata()
        ensure_admin_user()
        try:
            repaired = repair_stored_topics()
            if repaired:
                print(f"🧹 [Startup] Repaired {repaired} garbled Urdu topics.")
        except Exception as error:  # noqa: BLE001
            db.session.rollback()
            print(f"⚠️ [Startup] Topic repair skipped: {error}")

    from api.routes import api_bp
    app.register_blueprint(auth_bp, url_prefix='/api')
    app.register_blueprint(api_bp, url_prefix='/api')
    app.register_blueprint(live_bp, url_prefix='/api')
    app.register_blueprint(analysis_bp, url_prefix='/api')
    app.register_blueprint(crisis_bp, url_prefix='/api')
    app.register_blueprint(mobilization_bp, url_prefix='/api')
    app.register_blueprint(reports_bp, url_prefix='/api/reports')
    from api.president import president_bp
    app.register_blueprint(president_bp, url_prefix='/api')
    app.register_blueprint(world_monitor_bp, url_prefix='/api/world-monitor')

    @app.route('/api/admin/test-spike', methods=['POST'])
    def admin_test_spike():
        """Strategic-only test emit. Disabled unless ALLOW_TEST_EVENTS=true."""
        if not env_bool("ALLOW_TEST_EVENTS", False):
            return jsonify({"error": "Not found"}), 404
        if (getattr(g, "auth", None) or {}).get("r") != "strategic":
            return jsonify({"error": "Forbidden"}), 403
        alert = {
            "time": datetime.now().strftime("%I:%M %p"),
            "level": "LOW",
            "title": "[TEST] spike",
            "subtext": "Admin test event",
            "topic": "[TEST]",
            "volume": 0,
        }
        socketio.emit("new_spike", alert)
        return jsonify({"ok": True, "alert": alert})

    @app.route('/api/global-stats')
    def get_global_system_stats():
        total = SocialPost.query.count()
        positive = SocialPost.query.filter_by(sentiment='positive').count()
        return jsonify({
            "totalMentions": total,
            "positiveSentiment": positive,
            "positiveSentimentPercent": round(positive / total * 100) if total else 0,
            "activeTrends": TrendingTrend.query.count(),
            "fastTrends": TrendingTrend.query.filter(TrendingTrend.speed.in_(['FAST', 'VOLATILE'])).count(),
        })

    if start_workers is None:
        start_workers = env_bool("START_WORKERS", True)
    if start_workers:
        start_background_workers(app)

    return app


def start_background_workers(app):
    """Starts collector threads once, even when debug mode is on."""
    global _workers_started
    with _workers_lock:
        if _workers_started:
            return
        _workers_started = True
        threading.Thread(target=run_full_sync, args=(app,), daemon=True).start()
        threading.Thread(target=run_spike_detector, args=(app,), daemon=True).start()
        threading.Thread(target=run_trends_scheduler, args=(app,), daemon=True).start()
        threading.Thread(target=run_trendrank_scheduler, args=(app,), daemon=True).start()
        threading.Thread(target=run_live_sources_scheduler, args=(app,), daemon=True).start()
        threading.Thread(target=run_news_snapshotter, daemon=True).start()
        if env_bool("PRESIDENT_WATCH_ENABLED", True):
            from services.president.runner import run_president_scheduler
            from services.president.tone import run_tone_worker
            threading.Thread(target=run_president_scheduler, args=(app,), daemon=True).start()
            threading.Thread(target=run_tone_worker, args=(app,), daemon=True).start()
        print("🚀 Intel System 2026: All Workers Online.")


# Module-level instance so `python app.py` and WSGI servers (`app:app`) both work.
app = create_app()

if __name__ == "__main__":
    port = int(os.getenv("FLASK_PORT", 5003))
    debug = env_bool("FLASK_DEBUG", True)
    socketio.run(app, debug=debug, port=port, use_reloader=False, allow_unsafe_werkzeug=True)
