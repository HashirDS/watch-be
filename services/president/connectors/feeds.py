"""RSS connectors: APP search, APP listing, express.pk (Urdu) and Dawn home."""
import os
import re
import time
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from urllib.parse import urlparse

import feedparser

from ..text import strip_html
from .base import Connector, FetchResult, Throttled, dedupe, RawItem

# APP wraps every description: a header ("Associated Press Of Pakistan" + the title again)
# and a footer ("This post <title> first appeared on ... and owns the property."). Both only
# repeat the title, so they are cut and the body keeps the real paragraph(s).
_APP_FOOTER = re.compile(r"\b(?:This|The) post\b.{0,400}?\bfirst appeared on\b.{0,200}?and owns the property\.?", re.S)
_APP_HEADER = "Associated Press Of Pakistan"


def strip_app_wrapper(body, title):
    body = _APP_FOOTER.sub(" ", body).strip()
    if body.startswith(_APP_HEADER):
        body = body[len(_APP_HEADER):].strip()
    if title and body.startswith(title):
        body = body[len(title):].strip()
    return body


def parse_rfc822(raw):
    """RFC-822 date -> naive UTC datetime. Handles express.pk's 2-digit year.

    email.utils maps years 00-68 to 20xx and 69-99 to 19xx, so 'Thu, 19 Nov 26 06:25:23 +0000'
    becomes 2026-11-19 06:25:23. A fixed '%Y' strptime would reject it.
    """
    if not raw:
        return None
    try:
        parsed = parsedate_to_datetime(raw.strip())
    except (TypeError, ValueError, IndexError):
        return None
    if parsed.tzinfo is None:
        return parsed
    return parsed.astimezone(timezone.utc).replace(tzinfo=None)


def domain_of(url):
    host = (urlparse(url or "").hostname or "").lower()
    return host[4:] if host.startswith("www.") else host


def _entry_body(entry):
    content = entry.get("content") or []
    if content and isinstance(content, list):
        value = content[0].get("value") or ""
        if value.strip():
            return value
    return entry.get("summary") or entry.get("description") or ""


def parse_rss(content, source_name, lang_hint=None, strip_app_footer=False):
    """Parse an RSS body into RawItems. Raises ValueError when the body is not a feed."""
    parsed = feedparser.parse(content)
    if not parsed.entries and parsed.bozo and not parsed.feed:
        raise ValueError(f"not a feed: {parsed.bozo_exception}")
    items = []
    for entry in parsed.entries:
        url = (entry.get("link") or "").strip()
        title = strip_html(entry.get("title") or "")
        if not url.startswith("http") or not title:
            continue
        body = strip_html(_entry_body(entry))
        if strip_app_footer and body:
            body = strip_app_wrapper(body, title)
        published = parse_rfc822(entry.get("published") or entry.get("updated"))
        if published is None and entry.get("published_parsed"):
            published = datetime(*entry.published_parsed[:6])
        items.append(RawItem(
            source_name=source_name,
            url=url[:1000],
            title=title,
            body=body or None,
            published_at=published,
            source_item_id=(entry.get("id") or entry.get("guid") or "")[:300] or None,
            lang_hint=lang_hint,
            domain_or_account=domain_of(url),
        ))
    return dedupe(items), parsed.feed.get("title") or ""


class RssConnector(Connector):
    origin_country = "Pakistan"
    url = ""
    lang_hint = None
    strip_app_footer = False
    respect_robots = True

    def fetch(self, profile):
        try:
            response = self.get(self.url, conditional=True)
        except Throttled as error:
            return FetchResult("throttled", error.http_status, error_text=str(error))
        if response.status_code == 304:
            return FetchResult("ok", 304, [])
        try:
            items, _ = parse_rss(response.content, self.name, self.lang_hint, self.strip_app_footer)
        except ValueError as error:
            return FetchResult("error", response.status_code, error_text=str(error)[:300])
        return FetchResult("ok" if items else "empty", response.status_code, items)


class AppFeed(RssConnector):
    name = "APP listing"
    url = "https://www.app.com.pk/feed/"
    interval_s = 300
    lang_hint = "en"
    strip_app_footer = True


class ExpressUrdu(RssConnector):
    name = "express.pk"
    url = "https://www.express.pk/feed/"
    interval_s = 300
    lang_hint = "ur"


class DawnHome(RssConnector):
    """Separate from the existing Dawn collector, which keeps titles only every 15 min."""
    name = "Dawn home"
    url = "https://www.dawn.com/feeds/home"
    interval_s = 300
    lang_hint = "en"


class AppSearch(Connector):
    """APP WordPress search. Honours s= but matches loose words, so the gate decides."""
    name = "APP search"
    origin_country = "Pakistan"
    url = "https://www.app.com.pk/"
    interval_s = 300
    max_terms = 4
    respect_robots = True

    def robots_urls(self):
        return [self.url + "?feed=rss2&s=test"]  # the search URL shape actually requested

    def __init__(self, stagger_s=None):
        super().__init__()
        self.stagger_s = float(os.getenv("PRESIDENT_APP_STAGGER_S", "25")) if stagger_s is None else stagger_s

    def queries(self, profile):
        if profile is None:
            return []
        return [p.phrase for p in profile.primary("en")][: self.max_terms]

    def fetch(self, profile):
        terms = self.queries(profile)
        if not terms:
            return FetchResult("skipped", error_text="profile has no primary English phrase")
        items, problems, statuses, http_status = [], [], [], None
        for index, term in enumerate(terms):
            if index:
                time.sleep(self.stagger_s)  # stagger terms 20-30 s apart
            try:
                response = self.get(self.url, params={"feed": "rss2", "s": term})
                http_status = response.status_code
                found, channel = parse_rss(response.content, self.name, "en", strip_app_footer=True)
            except Throttled as error:
                statuses.append("throttled")
                problems.append(f"{term!r}: throttled")
                http_status = error.http_status
                continue
            except Exception as error:  # noqa: BLE001 - one bad term must not hide the others
                statuses.append("error")
                problems.append(f"{term!r}: {error}"[:200])
                continue
            if not channel.lower().startswith("search results for"):
                # The search was not honoured (the ProPakistani/ARY failure mode).
                statuses.append("error")
                problems.append(f"{term!r}: channel title {channel!r} is not a search result")
                continue
            statuses.append("ok" if found else "empty")
            items.extend(found)
        status = _combine(statuses)
        return FetchResult(status, http_status, dedupe(items), "; ".join(problems) or None)


def _combine(statuses):
    """One status for a multi-query run. Throttling wins so it is never hidden."""
    for status in ("throttled", "error", "ok", "empty"):
        if status in statuses:
            return status
    return "skipped"


# Public news feeds verified live on 2026-11-24: robots.txt allows the feed path, HTTP 200,
# valid RSS with items, newest item recent. Each was recorded as a fixture by
# tests/fixtures/president/record.py --feeds. (name, url, lang_hint, interval_s)
NEWS_FEEDS = (
    ("Express Tribune", "https://tribune.com.pk/feed/home", "en", 600),
    ("Geo News", "https://www.geo.tv/rss/1/1", "en", 600),
    ("The Nation", "https://www.nation.com.pk/rss/latest", "en", 600),
    ("Business Recorder", "https://www.brecorder.com/feeds/latest-news", "en", 600),
    ("ARY News", "https://arynews.tv/feed/", "en", 600),
    ("ARY News Urdu", "https://urdu.arynews.tv/feed/", "ur", 600),
    ("ProPakistani", "https://propakistani.pk/feed/", "en", 900),
    ("Daily Times", "https://dailytimes.com.pk/feed/", "en", 900),
    ("Pakistan Observer", "https://pakobserver.net/feed/", "en", 900),
    ("Minute Mirror", "https://minutemirror.com.pk/feed/", "en", 900),
    ("Aaj News", "https://www.aaj.tv/feeds/latest-news", "ur", 600),
    ("BBC Urdu", "https://feeds.bbci.co.uk/urdu/rss.xml", "ur", 600),
    ("Independent Urdu", "https://www.independenturdu.com/rss.xml", "ur", 900),
    ("Nawaiwaqt", "https://www.nawaiwaqt.com.pk/rss/latest", "ur", 600),
    ("Arab News Pakistan", "https://www.arabnews.pk/rss.xml", "en", 900),
    ("BBC Asia", "https://feeds.bbci.co.uk/news/world/asia/rss.xml", "en", 900),
    ("The Diplomat", "https://thediplomat.com/feed/", "en", 1800),
    # Added after a second live probe on 2026-11-24 (same checks). Section feeds go deeper than
    # the home feeds; overlapping stories are deduplicated on URL.
    ("Jang", "https://jang.com.pk/rss/1/1", "ur", 600),
    ("Express Urdu Pakistan", "https://www.express.pk/pakistan/feed/", "ur", 900),
    ("Dawn Pakistan", "https://www.dawn.com/feeds/pakistan", "en", 600),
    ("Dawn latest", "https://www.dawn.com/feeds/latest-news", "en", 600),
    ("Tribune Pakistan", "https://tribune.com.pk/feed/pakistan", "en", 900),
    ("Business Recorder Pakistan", "https://www.brecorder.com/feeds/pakistan", "en", 900),
    ("Daily Times Pakistan", "https://dailytimes.com.pk/pakistan/feed/", "en", 900),
)


# Outlets in NEWS_FEEDS that are not Pakistani.
FEED_COUNTRY = {"BBC Asia": "United Kingdom", "The Diplomat": "United States"}

# International outlets, verified live 2026-11-24 (robots allows, HTTP 200, RSS with items).
# They rarely name Pakistan's President; when they do, it shows how the office is seen abroad.
# (name, url, lang_hint, interval_s, country)
INTERNATIONAL_FEEDS = (
    ("BBC World", "https://feeds.bbci.co.uk/news/world/rss.xml", "en", 900, "United Kingdom"),
    ("The Independent World", "https://www.independent.co.uk/news/world/rss", "en", 1800, "United Kingdom"),
    ("Middle East Eye", "https://www.middleeasteye.net/rss", "en", 1800, "United Kingdom"),
    ("DW English", "https://rss.dw.com/rdf/rss-en-all", "en", 1800, "Germany"),
    ("France 24 Asia", "https://www.france24.com/en/asia-pacific/rss", "en", 1800, "France"),
    ("Khaleej Times", "https://www.khaleejtimes.com/stories.rss", "en", 1800, "United Arab Emirates"),
    ("The National UAE", "https://www.thenationalnews.com/arc/outboundfeeds/rss/?outputType=xml", "en", 1800, "United Arab Emirates"),
    ("Anadolu English", "https://www.aa.com.tr/en/rss/default?cat=guncel", "en", 1800, "Turkey"),
    ("Xinhua World", "https://english.news.cn/rss/worldrss.xml", "en", 1800, "China"),
    ("CGTN World", "https://www.cgtn.com/subscribe/rss/section/world.xml", "en", 1800, "China"),
    ("NDTV World", "https://feeds.feedburner.com/ndtvnews-world-news", "en", 1800, "India"),
    ("South China Morning Post Asia", "https://www.scmp.com/rss/3/feed", "en", 1800, "Hong Kong"),
    ("Nikkei Asia", "https://asia.nikkei.com/rss/feed/nar", "en", 1800, "Japan"),
)


def _feed_class(name, url, lang, interval, country):
    return type(f"Feed_{''.join(ch for ch in name if ch.isalnum())}", (RssConnector,), {
        "name": name, "url": url, "lang_hint": lang, "interval_s": interval, "origin_country": country,
    })


def news_feed_connectors():
    """One RssConnector per verified feed (ETag/IMS, robots.txt, retries, fetch log)."""
    connectors = [_feed_class(name, url, lang, interval, FEED_COUNTRY.get(name, "Pakistan"))()
                  for name, url, lang, interval in NEWS_FEEDS]
    connectors += [_feed_class(*feed)() for feed in INTERNATIONAL_FEEDS]
    return connectors
