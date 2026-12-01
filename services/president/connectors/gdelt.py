"""GDELT DOC 2.0 artlist. One query per 15 minutes, through the shared GDELT lock.

All GDELT traffic in Pulseint goes through services.gdelt.gdelt_get, which keeps calls
at least 6 s apart and backs off for 15 minutes after an HTTP 429, so this watch and the
existing news collector can never burst together.
"""
import json
import os

import requests

from services import gdelt as gdelt_client
from services.parsers import parse_gdelt_datetime

from .base import MAX_CATCH_UP_H, Connector, FetchResult, RawItem, dedupe, offline_hours
from .feeds import domain_of
from ..text import strip_html

_THROTTLE_MARKERS = ("please limit requests", "one every 5 seconds", "rate limit")
_LANGS = {"english": "en", "urdu": "ur"}
PHRASES_PER_QUERY = 5


def classify_gdelt(status_code, body):
    """Return (status, articles_or_None, note).

    - HTTP 429, or a plain-text throttle notice      -> throttled
    - an empty body or a bare {}                      -> throttled (GDELT's ambiguous reply;
                                                         never recorded as "no articles")
    - JSON with an "articles" list, empty             -> empty
    - JSON with articles                              -> ok
    - any other text (e.g. a query syntax message)    -> error, with the text kept
    """
    text = (body or "").strip()
    lowered = text.lower()
    if status_code == 429 or any(marker in lowered for marker in _THROTTLE_MARKERS):
        return "throttled", None, text[:300] or f"HTTP {status_code}"
    if not text or text == "{}":
        return "throttled", None, "empty body / bare {} (GDELT gives this when throttling)"
    try:
        payload = json.loads(text)
    except ValueError:
        return "error", None, text[:300]
    if not isinstance(payload, dict):
        return "error", None, "unexpected JSON shape"
    if "articles" not in payload:
        if not payload:
            return "throttled", None, "bare {}"
        return "error", None, f"JSON without articles: keys {sorted(payload)[:5]}"
    articles = payload.get("articles") or []
    return ("ok" if articles else "empty"), articles, None


def articles_to_items(articles, source_name):
    items = []
    for article in articles:
        url = str(article.get("url") or "").strip()
        title = strip_html(article.get("title") or "")
        if not url.startswith("http") or not title:
            continue
        items.append(RawItem(
            source_name=source_name,
            url=url[:1000],
            title=title,
            body=None,
            # seendate is when GDELT saw the article, the closest it gives to a publish time.
            published_at=parse_gdelt_datetime(article.get("seendate")),
            source_item_id=None,
            lang_hint=_LANGS.get(str(article.get("language") or "").lower()),
            domain_or_account=(article.get("domain") or domain_of(url))[:200],
            origin_country=(str(article.get("sourcecountry") or "").strip() or None),
        ))
    return dedupe(items)


def build_queries(phrases, extra=""):
    """GDELT queries: quoted phrases OR'ed in groups of five. One query is sent per run."""
    queries = []
    for start in range(0, len(phrases), PHRASES_PER_QUERY):
        chunk = [f'"{p}"' for p in phrases[start:start + PHRASES_PER_QUERY]]
        query = chunk[0] if len(chunk) == 1 else "(" + " OR ".join(chunk) + ")"
        queries.append(f"{query} {extra}".strip())
    return queries


class GdeltDoc(Connector):
    name = "GDELT DOC"
    interval_s = 900  # 1 query / 15 min
    retries = 0       # never retry into a throttle

    def __init__(self):
        super().__init__()
        self._cursor = 0
        self.extra = os.getenv("PRESIDENT_GDELT_EXTRA", "").strip()
        self.timespan = os.getenv("PRESIDENT_GDELT_TIMESPAN", "24h")

    def queries(self, profile):
        if profile is None:
            return []
        # GDELT searches English text; Urdu-script phrases are not sent.
        phrases = [p.phrase for p in profile.phrases if p.is_primary and p.script in ("en", "roman")]
        return build_queries(phrases, self.extra)

    def fetch(self, profile):
        queries = self.queries(profile)
        if not queries:
            return FetchResult("skipped", error_text="profile has no primary English/roman phrase")
        query = queries[self._cursor % len(queries)]
        self._cursor += 1
        timespan = self.timespan
        gap = offline_hours(self.name)
        if gap is not None and gap > 24:
            timespan = f"{int(min(MAX_CATCH_UP_H, gap + 2))}h"
        params = {
            "query": query, "mode": "artlist", "maxrecords": 75, "format": "json",
            "timespan": timespan, "sort": "datedesc",
        }
        try:
            response = gdelt_client.gdelt_get(params, timeout=self.timeout_s)
        except requests.HTTPError as error:
            response = getattr(error, "response", None)
            if response is None:  # still inside the 15-minute back-off window
                return FetchResult("throttled", None, error_text=str(error)[:300])
            status, _, note = classify_gdelt(response.status_code, response.text)
            if status != "throttled":
                status = "error"
            return FetchResult(status, response.status_code, error_text=note or str(error)[:300])
        except requests.RequestException as error:
            return FetchResult("error", None, error_text=str(error)[:300])
        status, articles, note = classify_gdelt(response.status_code, response.text)
        items = articles_to_items(articles or [], self.name)
        return FetchResult(status, response.status_code, items, note)
