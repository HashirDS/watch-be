"""Key-gated sources. A missing key means the source is skipped and logged as skipped.

Nothing falls back to another source, and keys are never written to logs or errors.
"""
import json
import os
import re
from dataclasses import replace
from datetime import datetime, timedelta

import requests

from ..text import strip_html
from .base import MAX_CATCH_UP_H, Connector, FetchResult, Throttled, RawItem, dedupe, offline_hours
from .feeds import domain_of
from .social import parse_iso

_SECRET = re.compile(r"(?i)\b(apikey|key|token)=[^&\s]+")


def redact(text):
    return _SECRET.sub(r"\1=REDACTED", str(text or ""))


def gnews_query(phrases, limit=200):
    """Quoted phrases OR'ed, cut to whole phrases within GNews's 200-character limit."""
    parts = []
    for phrase in phrases:
        candidate = " OR ".join(parts + [f'"{phrase}"'])
        if len(candidate) > limit:
            break
        parts.append(f'"{phrase}"')
    return " OR ".join(parts)


COUNTRY_CODES = {
    "pk": "Pakistan", "in": "India", "us": "United States", "gb": "United Kingdom", "ae": "United Arab Emirates",
    "sa": "Saudi Arabia", "cn": "China", "tr": "Turkey", "de": "Germany", "fr": "France", "qa": "Qatar",
    "af": "Afghanistan", "bd": "Bangladesh", "ca": "Canada", "au": "Australia", "jp": "Japan", "hk": "Hong Kong",
    "sg": "Singapore", "ir": "Iran", "ru": "Russia",
}


def country_name(code):
    code = str(code or "").strip().lower()
    return COUNTRY_CODES.get(code, code.upper()) if code else None


def parse_gnews(payload, source_name):
    items = []
    for article in (payload or {}).get("articles") or []:
        url = (article.get("url") or "").strip()
        title = strip_html(article.get("title") or "")
        if not url.startswith("http") or not title:
            continue
        body = " ".join(part for part in (
            strip_html(article.get("description") or ""), strip_html(article.get("content") or ""),
        ) if part)
        items.append(RawItem(
            source_name=source_name, url=url[:1000], title=title, body=body or None,
            published_at=parse_iso(article.get("publishedAt")),
            source_item_id=(article.get("id") or "")[:300] or None, lang_hint=article.get("lang") or "en",
            domain_or_account=domain_of(((article.get("source") or {}).get("url")) or url),
            origin_country=country_name((article.get("source") or {}).get("country")),
        ))
    return dedupe(items)


def parse_youtube(payload, source_name, lang_hint=None):
    items = []
    for entry in (payload or {}).get("items") or []:
        video_id = (entry.get("id") or {}).get("videoId")
        snippet = entry.get("snippet") or {}
        title = strip_html(snippet.get("title") or "")  # titles arrive HTML-escaped (&#39;)
        if not video_id or not title:
            continue
        items.append(RawItem(
            source_name=source_name, url=f"https://www.youtube.com/watch?v={video_id}", title=title,
            body=strip_html(snippet.get("description") or "") or None,
            published_at=parse_iso(snippet.get("publishedAt")), source_item_id=video_id,
            lang_hint=lang_hint, domain_or_account=(snippet.get("channelTitle") or snippet.get("channelId") or "")[:200],
        ))
    return dedupe(items)


def _http_error(name, error):
    response = getattr(error, "response", None)
    code = getattr(response, "status_code", None)
    body = (getattr(response, "text", "") or "")[:300]
    quota = any(word in body.lower() for word in ("quota", "rate limit", "too many requests", "request limit"))
    if code == 403 and quota:
        return FetchResult("throttled", code, error_text=redact(body))
    return FetchResult("error", code, error_text=redact(f"{name}: {error} {body}")[:300])


class GNewsSearch(Connector):
    name = "GNews search"
    url = "https://gnews.io/api/v4/search"
    interval_s = 900  # ~100 requests/day budget
    requires_env = ("GNEWS_API_KEY",)
    retries = 0
    # Alternate Pakistan-only and worldwide coverage; still one request per run.
    SCOPES = ("pk", None)

    def __init__(self):
        super().__init__()
        self._turn = 0

    def queries(self, profile):
        if profile is None:
            return []
        query = gnews_query([p.phrase for p in profile.primary("en")])  # Urdu is not a GNews lang
        return [query] if query else []

    def fetch(self, profile):
        key = os.getenv("GNEWS_API_KEY", "")
        if not key:
            return FetchResult("skipped", error_text="GNEWS_API_KEY is not set")
        queries = self.queries(profile)
        if not queries:
            return FetchResult("skipped", error_text="profile has no primary English phrase")
        scope = self.SCOPES[self._turn % len(self.SCOPES)]
        self._turn += 1
        params = {
            "q": queries[0], "lang": "en", "in": "title,description,content",
            "max": 10, "sortby": "publishedAt", "apikey": key,
        }
        if scope:
            params["country"] = scope
        try:
            response = self.get(self.url, params=params)
        except Throttled as error:
            return FetchResult("throttled", error.http_status, error_text="HTTP 429 (daily request limit)")
        except requests.HTTPError as error:
            return _http_error(self.name, error)
        except requests.RequestException as error:
            return FetchResult("error", None, error_text=redact(error)[:300])
        try:
            items = parse_gnews(json.loads(response.content), self.name)
        except ValueError as error:
            return FetchResult("error", response.status_code, error_text=str(error)[:300])
        return FetchResult("ok" if items else "empty", response.status_code, items)


class YouTubeSearch(Connector):
    """Titles and descriptions only. Alternates English and Urdu variants each run."""
    name = "YouTube search"
    url = "https://www.googleapis.com/youtube/v3/search"
    interval_s = 900  # ~100 searches/day at 100 quota units each
    requires_env = ("YOUTUBE_API_KEY",)
    retries = 0

    def __init__(self):
        super().__init__()
        self._turn = 0

    def queries(self, profile):
        if profile is None:
            return []
        variants = []
        for scripts, lang in ((("en", "roman"), "en"), (("ur",), "ur")):
            phrases = [p.phrase for p in profile.phrases if p.is_primary and p.script in scripts]
            if phrases:
                variants.append(("|".join(f'"{p}"' for p in phrases[:5]), lang))  # | = OR
        return variants

    def fetch(self, profile):
        key = os.getenv("YOUTUBE_API_KEY", "")
        if not key:
            return FetchResult("skipped", error_text="YOUTUBE_API_KEY is not set")
        variants = self.queries(profile)
        if not variants:
            return FetchResult("skipped", error_text="profile has no primary phrase")
        query, lang = variants[self._turn % len(variants)]
        self._turn += 1
        # Same quota per search whatever the window; 72 h catches videos posted between searches.
        lookback = int(os.getenv("PRESIDENT_YOUTUBE_LOOKBACK_H", "72"))
        gap = offline_hours(self.name)
        if gap is not None:
            lookback = int(max(lookback, min(MAX_CATCH_UP_H, gap + 6)))
        after = (datetime.utcnow() - timedelta(hours=lookback)).strftime("%Y-%m-%dT%H:%M:%SZ")
        params = {
            "part": "snippet", "q": query, "type": "video", "order": "date", "publishedAfter": after,
            "regionCode": "PK", "relevanceLanguage": lang, "maxResults": 25, "key": key,
        }
        try:
            response = self.get(self.url, params=params)
        except Throttled as error:
            return FetchResult("throttled", error.http_status, error_text="HTTP 429")
        except requests.HTTPError as error:
            return _http_error(self.name, error)
        except requests.RequestException as error:
            return FetchResult("error", None, error_text=redact(error)[:300])
        try:
            items = parse_youtube(json.loads(response.content), self.name, lang)
        except ValueError as error:
            return FetchResult("error", response.status_code, error_text=str(error)[:300])
        items, note = self.with_statistics(items, key)
        return FetchResult("ok" if items else "empty", response.status_code, items, note)

    def with_statistics(self, items, key):
        """Add public view/like/comment counts (videos.list, 1 quota unit). Failure keeps the items."""
        ids = [item.source_item_id for item in items if item.source_item_id][:50]
        if not ids:
            return items, None
        try:
            response = self.get("https://www.googleapis.com/youtube/v3/videos",
                                params={"part": "statistics", "id": ",".join(ids), "key": key})
            stats = {v["id"]: v.get("statistics") or {} for v in json.loads(response.content).get("items") or []}
        except Exception as error:  # noqa: BLE001 - counts are optional
            return items, redact(f"statistics unavailable: {error}")[:200]

        def num(value):
            try:
                return int(value)
            except (TypeError, ValueError):
                return None

        out = []
        for item in items:
            st = stats.get(item.source_item_id)
            if st:
                item = replace(item, metrics={"views": num(st.get("viewCount")), "likes": num(st.get("likeCount")),
                                              "replies": num(st.get("commentCount"))})
            out.append(item)
        return out, None
