import time
from datetime import datetime, timedelta

from database.db import db
from database.models import TrendRank
from services.live_sources import store_points
from services.parsers import parse_trends24_html
from services.sources import http_get, record_error, record_ok

URL = "https://trends24.in/pakistan/"
TOP_N = 10  # Top N trends per hourly card
SOURCE_NAME = "x_rank"
REFRESH_SECONDS = 900


def save_trend_cards(cards) -> int:
    """Replaces the TrendRank history with the hourly cards from the page.

    The page itself carries the last ~24 hours, so a full replace keeps the
    table free of duplicates and always in step with the source.
    """
    rows = []
    now_hour = datetime.utcnow().replace(minute=0, second=0, microsecond=0)
    for index, card in enumerate(cards):
        captured_at = card.get("captured_at") or (now_hour - timedelta(hours=index))
        for trend in card["trends"][:TOP_N]:
            rows.append(TrendRank(
                window_index=index + 1,
                captured_at=captured_at,
                hashtag=trend["name"][:200],
                rank=trend["rank"],
                card_index=index,
            ))
    if not rows:
        return 0
    TrendRank.query.delete(synchronize_session=False)
    db.session.add_all(rows)
    db.session.commit()
    return len(rows)


def scrape_and_store_trends():
    """Reads the hourly trend cards (plain HTTP - no browser needed) and stores ranks."""
    trend_history = {}
    try:
        cards = parse_trends24_html(http_get(URL, timeout=30).text, top_n=TOP_N)
    except Exception as error:  # noqa: BLE001
        record_error(SOURCE_NAME, error)
        print(f"⚠️ TrendRank Scraper Error: {error}")
        return trend_history

    record_ok(SOURCE_NAME, len(cards))
    try:
        saved = save_trend_cards(cards)
        if cards:
            newest = cards[0]
            store_points(SOURCE_NAME, [
                {"topic": t["name"], "volume": t["volume"], "rank": t["rank"]}
                for t in newest["trends"]
            ])
    except Exception as error:  # noqa: BLE001
        db.session.rollback()
        print(f"⚠️ TrendRank Store Error: {error}")
        return trend_history

    for index, card in enumerate(cards):
        for trend in card["trends"]:
            trend_history.setdefault(trend["name"], {})[index] = trend["rank"]
    print(f"✅ TrendRank: {saved} rows saved across {len(trend_history)} unique tags.")
    return trend_history


def run_trendrank_scheduler(app):
    """Refreshes hourly rank history every 15 minutes inside the Flask app context."""
    print("⚡ TrendRank Scheduler Active")
    while True:
        try:
            with app.app_context():
                scrape_and_store_trends()
        except Exception as e:
            print(f"⚠️ TrendRank Scheduler Error: {e}")
        time.sleep(REFRESH_SECONDS)
