from services.live_sources import fetch_google_trends


def fetch_google_rss(geo: str = "PK"):
    """Trending searches for a country from Google's current RSS feed."""
    return [
        {"topic": item["topic"], "count": item["volume"], "label": item["label"], "speed": "FAST"}
        for item in fetch_google_trends(geo)
    ]
