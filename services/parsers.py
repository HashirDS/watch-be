"""Pure parsing functions for every external source.

Nothing in this module touches the network or the database, so each function
can be unit-tested with a small saved sample of the upstream response.
"""
import html as html_lib
import re
from datetime import datetime, timezone

from bs4 import BeautifulSoup

PLACEHOLDERS = {"", "-", "–", "—", "n/a"}


# ----------------------------------------------------------------- encoding
def fix_mojibake(value):
    """Repairs UTF-8 text that was wrongly decoded as Latin-1 ("Ù¾Ø§Ú©" -> "پاک").

    Text that is already correct (including real Urdu or plain English) is returned unchanged.
    """
    if not isinstance(value, str) or not value:
        return value
    try:
        repaired = value.encode("latin-1").decode("utf-8")
    except (UnicodeEncodeError, UnicodeDecodeError):
        return value
    return repaired


# ----------------------------------------------------------------- hashtags
def clean_hashtag(raw_tag) -> str:
    """Normalise a hashtag. Keeps Urdu / non-Latin letters (\\w is Unicode-aware)."""
    if not raw_tag:
        return ""
    tag = str(raw_tag).strip()
    if tag.startswith("#"):
        tag = tag[1:]
    tag = re.sub(r"\s+", "", tag, flags=re.UNICODE)
    tag = re.sub(r"[^\w]+", "", tag, flags=re.UNICODE)
    if not tag or tag.isdigit() or len(tag) < 2:
        return ""
    return f"#{tag}"


def split_hashtags(raw_value) -> list:
    """Split a comma separated hashtag column into clean, de-duplicated tags."""
    tags, seen = [], set()
    for chunk in str(raw_value or "").split(","):
        cleaned = clean_hashtag(chunk)
        if cleaned and cleaned not in seen:
            seen.add(cleaned)
            tags.append(cleaned)
    return tags


# ------------------------------------------------------------------ volumes
def parse_volume(raw_volume, default_multiplier: int = 1) -> int:
    """'14K' -> 14000, '1.2M' -> 1200000, '5,000+' -> 5000.

    default_multiplier is applied when the text carries no K/M suffix
    (twitter-trending.com prints bare numbers that mean thousands).
    """
    if raw_volume is None:
        return 0
    cleaned = str(raw_volume).strip().upper().replace(",", "").replace("+", "")
    if cleaned.lower() in PLACEHOLDERS:
        return 0
    multiplier = default_multiplier
    if cleaned.endswith("K"):
        multiplier, cleaned = 1_000, cleaned[:-1]
    elif cleaned.endswith("M"):
        multiplier, cleaned = 1_000_000, cleaned[:-1]
    elif cleaned.endswith("B"):
        multiplier, cleaned = 1_000_000_000, cleaned[:-1]
    try:
        value = float(cleaned)
    except ValueError:
        return 0
    return max(int(round(value * multiplier)), 0)


# ------------------------------------------------- twitter-trending.com (X)
# The statistics page holds four tables, each under a div.tablo_s_baslik heading:
# "last 24 hours", "last 7 days", "last 30 days", "last 365 days". The first three print
# volumes in thousands ("14" = 14K, "0.5" = 500); the 365-day table prints full counts
# ("509000" = 509K). Checked against the live page on 2026-11-24
# (tests/fixtures/twitter_trending_pakistan_2026-11-24.html).
TWITTER_TRENDING_WINDOWS = {"last 24 hours": "24h", "last 7 days": "7d", "last 30 days": "30d", "last 365 days": "365d"}
FULL_COUNT_WINDOWS = {"365d"}


def _twitter_trending_sections(soup):
    """{window: [row div, ...]} in page order. Rows before any heading go under None."""
    sections = {}
    current = None
    for element in soup.find_all("div"):
        classes = element.get("class") or []
        if "tablo_s_baslik" in classes:
            current = TWITTER_TRENDING_WINDOWS.get(element.get_text(" ", strip=True).lower(), "other")
        elif "tablo_so_siralama" in classes:
            sections.setdefault(current, []).append(element)
    return sections


def parse_twitter_trending_html(page_html: str, limit: int = 15, window: str = "24h") -> list:
    """Hashtags from one table of https://www.twitter-trending.com/<country>/statistics.

    window picks the table ("24h" = what is trending now; also "7d", "30d", "365d").
    Pages without table headings (older layout) are read as one table in thousands.
    Placeholder "-" rows and non-hashtags are skipped; a hashtag listed twice keeps its
    larger volume. Returns best volume first: [{"hashtag", "volume", "label", "source"}].
    """
    soup = BeautifulSoup(page_html or "", "html.parser")
    sections = _twitter_trending_sections(soup)
    if set(sections) - {None}:
        rows = sections.get(window, [])
    else:
        rows = sections.get(None, [])
    multiplier = 1 if window in FULL_COUNT_WINDOWS and set(sections) - {None} else 1_000
    best = {}
    order = []
    display = {}
    for row in rows:
        word_tag = row.find("span", class_="tablo_so_word")
        volume_tag = row.find("span", class_="tablo_so_volume")
        if not word_tag:
            continue
        topic = word_tag.get_text(strip=True)
        if topic.lower() in PLACEHOLDERS or not topic.startswith("#"):
            continue
        tag = clean_hashtag(topic)
        if not tag:
            continue
        volume_text = volume_tag.get_text(strip=True) if volume_tag else ""
        volume = parse_volume(volume_text, default_multiplier=multiplier)
        key = tag.casefold()  # X hashtags are case-insensitive: #ShieldOfNation == #shieldofnation
        if key not in best:
            order.append(key)
            best[key] = volume
            display[key] = tag
        elif volume > best[key]:
            best[key] = volume
    ranked = sorted(order, key=lambda k: (-best[k], order.index(k)))
    return [
        {
            "hashtag": display[key],
            "volume": best[key],
            "label": format_volume(best[key]),
            "source": "twitter-trending.com",
        }
        for key in ranked[:limit]
    ]


def format_volume(volume: int) -> str:
    if not volume:
        return "N/A"
    if volume >= 1_000_000:
        return f"{volume / 1_000_000:.1f}M".replace(".0M", "M")
    if volume >= 1_000:
        return f"{volume / 1_000:.1f}K".replace(".0K", "K")
    return str(volume)


# ------------------------------------------------------------- trends24.in
def parse_trends24_html(page_html: str, top_n: int = 10) -> list:
    """Hourly cards of https://trends24.in/<country>/ (plain HTML, no browser needed).

    Returns newest first: [{"captured_at": naive-UTC datetime | None,
                            "trends": [{"name", "rank", "volume"}]}].
    """
    soup = BeautifulSoup(page_html or "", "html.parser")
    cards = []
    for ol in soup.find_all("ol", class_="trend-card__list"):
        captured_at = None
        header = ol.find_previous_sibling(attrs={"data-timestamp": True})
        if header is None and ol.parent is not None:
            header = ol.parent.find(attrs={"data-timestamp": True})
        if header is not None:
            try:
                captured_at = datetime.fromtimestamp(
                    float(header["data-timestamp"]), tz=timezone.utc
                ).replace(tzinfo=None)
            except (TypeError, ValueError, OSError):
                captured_at = None
        trends = []
        for li in ol.find_all("li"):
            link = li.find("a", class_="trend-link") or li.find("a")
            if not link:
                continue
            name = link.get_text(strip=True)
            if not name:
                continue
            count_tag = li.find("span", class_="tweet-count")
            raw_count = ""
            if count_tag is not None:
                raw_count = count_tag.get("data-count") or count_tag.get_text(strip=True)
            trends.append({
                "name": name,
                "rank": len(trends) + 1,
                "volume": parse_volume(raw_count),
            })
            if len(trends) >= top_n:
                break
        if trends:
            cards.append({"captured_at": captured_at, "trends": trends})
    return cards


# ---------------------------------------------------------------- ARY News
def parse_ary_payload(data) -> list:
    """ARY's API has used several envelope keys; accept all of them."""
    if isinstance(data, list):
        entries = data
    elif isinstance(data, dict):
        entries = (
            data.get("specific_post")
            or data.get("posts")
            or data.get("data")
            or []
        )
    else:
        entries = []
    results = []
    for item in entries:
        if not isinstance(item, dict):
            continue
        title = html_lib.unescape(str(item.get("title") or "")).strip()
        link = item.get("permalink") or item.get("url") or item.get("link")
        if not title or not link:
            continue
        results.append({
            "title": title,
            "description": item.get("excerpt") or item.get("description") or item.get("content") or "",
            "url": link,
            "published_at": item.get("date") or item.get("published_at"),
        })
    return results


# ------------------------------------------------------------ Google Trends
GOOGLE_TRENDS_RSS = "https://trends.google.com/trending/rss"


def parse_google_trends_entries(entries) -> list:
    """feedparser entries of the Google Trends 'trending now' RSS feed."""
    results = []
    for rank, entry in enumerate(entries or [], start=1):
        title = (_field(entry, "title") or "").strip()
        if not title:
            continue
        traffic_text = _field(entry, "ht_approx_traffic") or ""
        results.append({
            "topic": title,
            "volume": parse_volume(traffic_text),
            "label": traffic_text or "N/A",
            "rank": rank,
            "published": _field(entry, "published"),
            "link": _field(entry, "link"),
        })
    return results


def _field(entry, name):
    if isinstance(entry, dict):
        return entry.get(name)
    return getattr(entry, name, None)


# ------------------------------------------------------------------ Bluesky
def parse_bluesky_trends(payload) -> list:
    items = []
    if not isinstance(payload, dict):
        return items
    for rank, trend in enumerate(payload.get("trends") or payload.get("topics") or [], start=1):
        name = trend.get("displayName") or trend.get("topic")
        if not name:
            continue
        link = trend.get("link") or ""
        if link.startswith("/"):
            link = f"https://bsky.app{link}"
        items.append({
            "topic": name,
            "volume": int(trend.get("postCount") or 0),
            "rank": rank,
            "status": trend.get("status"),
            "category": trend.get("category"),
            "link": link,
        })
    return items


# ----------------------------------------------------------------- Mastodon
def parse_mastodon_tags(payload) -> list:
    items = []
    for rank, tag in enumerate(payload if isinstance(payload, list) else [], start=1):
        name = tag.get("name")
        if not name:
            continue
        history = tag.get("history") or []
        uses = 0
        if history:
            try:
                uses = int(history[0].get("uses") or 0)
            except (TypeError, ValueError):
                uses = 0
        items.append({"topic": f"#{name}", "volume": uses, "rank": rank, "link": tag.get("url")})
    return items


# -------------------------------------------------------------------- GDELT
def parse_gdelt_datetime(value):
    """'20261112T063000Z' -> naive UTC datetime."""
    try:
        return datetime.strptime(str(value), "%Y%m%dT%H%M%SZ")
    except (TypeError, ValueError):
        return None


def parse_gdelt_articles(payload) -> list:
    items = []
    if not isinstance(payload, dict):
        return items
    for article in payload.get("articles") or []:
        title = (article.get("title") or "").strip()
        url = article.get("url")
        if not title or not url:
            continue
        items.append({
            "title": title,
            "url": url,
            "domain": article.get("domain") or "",
            "language": article.get("language") or "",
            "country": article.get("sourcecountry") or "",
            "seen_at": parse_gdelt_datetime(article.get("seendate")),
            "image": article.get("socialimage") or None,
        })
    return items


def parse_gdelt_timeline(payload) -> list:
    points = []
    if not isinstance(payload, dict):
        return points
    for series in payload.get("timeline") or []:
        for row in series.get("data") or []:
            moment = parse_gdelt_datetime(row.get("date"))
            if moment is None:
                continue
            points.append({"t": moment.isoformat() + "Z", "value": row.get("value") or 0})
        break
    return points


# ------------------------------------------------------ world event sources
def parse_usgs_earthquakes(payload, limit: int = 50) -> list:
    items = []
    if not isinstance(payload, dict):
        return items
    for feature in payload.get("features") or []:
        props = feature.get("properties") or {}
        coords = (feature.get("geometry") or {}).get("coordinates") or [None, None, None]
        when = None
        if props.get("time") is not None:
            try:
                when = datetime.fromtimestamp(props["time"] / 1000, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            except (TypeError, ValueError, OSError):
                when = None
        items.append({
            "id": feature.get("id"),
            "type": "earthquake",
            "title": props.get("title") or props.get("place"),
            "magnitude": props.get("mag"),
            "place": props.get("place"),
            "time": when,
            "lon": coords[0],
            "lat": coords[1],
            "depth_km": coords[2] if len(coords) > 2 else None,
            "url": props.get("url"),
            "tsunami": bool(props.get("tsunami")),
            "alert": props.get("alert"),
        })
    items.sort(key=lambda item: item["time"] or "", reverse=True)
    return items[:limit]


def parse_eonet_events(payload, limit: int = 50) -> list:
    items = []
    if not isinstance(payload, dict):
        return items
    for event in payload.get("events") or []:
        geometry = (event.get("geometry") or [{}])[-1]
        coords = geometry.get("coordinates") or [None, None]
        lon, lat = (coords[0], coords[1]) if coords and not isinstance(coords[0], list) else (None, None)
        categories = [c.get("title") for c in event.get("categories") or [] if c.get("title")]
        items.append({
            "id": event.get("id"),
            "type": (categories[0] if categories else "event"),
            "title": event.get("title"),
            "time": geometry.get("date"),
            "lon": lon,
            "lat": lat,
            "url": event.get("link"),
        })
    items.sort(key=lambda item: item["time"] or "", reverse=True)
    return items[:limit]


GDACS_EVENTS_URL = "https://www.gdacs.org/gdacsapi/api/events/geteventlist/SEARCH"


def parse_gdacs_geojson(payload, limit: int = 50) -> list:
    """GeoJSON from the public GDACS events API (the old RSS URL is behind a bot wall)."""
    items = []
    if not isinstance(payload, dict):
        return items
    for feature in payload.get("features") or []:
        props = feature.get("properties") or {}
        coords = (feature.get("geometry") or {}).get("coordinates") or [None, None]
        lon = lat = None
        if coords and not isinstance(coords[0], list) and len(coords) >= 2:
            lon, lat = coords[0], coords[1]
        url = props.get("url")
        if isinstance(url, dict):
            url = url.get("report") or url.get("details") or url.get("geometry")
        title = (props.get("eventname") or props.get("name") or props.get("description") or "").strip()
        if not title:
            continue
        event_id = props.get("eventid")
        event_type = props.get("eventtype") or "disaster"
        items.append({
            "id": f"{event_type}-{event_id}" if event_id is not None else feature.get("id"),
            "type": event_type,
            "title": title,
            "alert": props.get("alertlevel"),
            "country": props.get("country"),
            "time": props.get("fromdate") or props.get("datemodified"),
            "lat": lat,
            "lon": lon,
            "url": url,
        })
    return items[:limit]


def looks_like_html(content) -> bool:
    """True when a 'feed' URL actually returned a web page instead of RSS/XML/JSON."""
    if content is None:
        return False
    if isinstance(content, bytes):
        head = content[:200].lstrip().lower()
    else:
        head = str(content)[:200].lstrip().lower()
    return head.startswith(b"<!doctype html") or head.startswith(b"<html") if isinstance(head, bytes) else (
        head.startswith("<!doctype html") or head.startswith("<html")
    )


def parse_gdacs_entries(entries, limit: int = 50) -> list:
    items = []
    for entry in entries or []:
        title = (_field(entry, "title") or "").strip()
        if not title:
            continue
        items.append({
            "id": _field(entry, "id") or _field(entry, "link"),
            "type": _field(entry, "gdacs_eventtype") or "disaster",
            "title": title,
            "alert": _field(entry, "gdacs_alertlevel"),
            "country": _field(entry, "gdacs_country"),
            "time": _field(entry, "published"),
            "lat": _to_float(_field(entry, "geo_lat")),
            "lon": _to_float(_field(entry, "geo_long")),
            "url": _field(entry, "link"),
        })
    return items[:limit]


def _to_float(value):
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _to_int(value):
    try:
        return int(str(value).replace(",", "").split(".")[0])
    except (TypeError, ValueError):
        return 0


def parse_unhcr_population(payload, limit: int = 50) -> list:
    """UNHCR population/v1 items -> [{name, totalDisplaced, iso, year}]."""
    items = []
    if not isinstance(payload, dict):
        return items
    for row in payload.get("items") or []:
        name = (row.get("coa_name") or row.get("coa") or "").strip()
        if not name or name == "-":
            continue
        displaced = (
            _to_int(row.get("refugees"))
            + _to_int(row.get("asylum_seekers"))
            + _to_int(row.get("idps"))
            + _to_int(row.get("oip"))
            + _to_int(row.get("stateless"))
        )
        if displaced <= 0:
            continue
        items.append({
            "name": name,
            "iso": row.get("coa_iso") or "",
            "year": row.get("year"),
            "totalDisplaced": displaced,
        })
    items.sort(key=lambda item: item["totalDisplaced"], reverse=True)
    return items[:limit]
