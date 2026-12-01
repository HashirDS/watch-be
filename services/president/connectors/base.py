"""Common connector interface, HTTP helper with retry/backoff and conditional GET.

Status meanings (written to watch_fetch_log):
  ok         the source answered and was parsed; items may still be 0 after a 304
  empty      the source answered correctly with no items at all
  throttled  the source asked us to slow down (429, a throttle notice, GDELT's bare {})
  error      network failure, HTTP error, or a body we could not parse
  skipped    not attempted: missing API key, or the profile gives no query terms
A throttled source is never reported as zero items.
"""
import threading
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import datetime
from typing import Optional

import requests

from services.sources import USER_AGENT

STATUSES = ("ok", "empty", "throttled", "error", "skipped")
RETRY_STATUS = {500, 502, 503, 504}


@dataclass(frozen=True)
class RawItem:
    source_name: str
    url: str
    title: str
    body: Optional[str] = None
    published_at: Optional[datetime] = None  # naive UTC
    source_item_id: Optional[str] = None
    lang_hint: Optional[str] = None
    domain_or_account: str = ""
    # Public engagement counts when the platform gives them: likes, shares, replies, views.
    metrics: Optional[dict] = None
    # Country of the publishing outlet when the source says so per item (GDELT, GNews).
    origin_country: Optional[str] = None


@dataclass
class FetchResult:
    status: str
    http_status: Optional[int] = None
    items: list = field(default_factory=list)
    error_text: Optional[str] = None

    def __post_init__(self):
        if self.status not in STATUSES:
            raise ValueError(f"unknown fetch status {self.status!r}")


class Throttled(Exception):
    """Raised inside a fetch when the source signals rate limiting."""

    def __init__(self, message, http_status=None):
        super().__init__(message)
        self.http_status = http_status


class Connector(ABC):
    name = ""
    interval_s = 300
    enabled = True
    requires_env = ()
    timeout_s = 25
    retries = 2  # extra attempts on network errors and 5xx, never on throttling
    respect_robots = False  # feed/HTML connectors set True; documented APIs do not
    # Country of the outlet for every item of this connector; None = per item or not known
    # (social platforms are reported as "Social platforms", not as a country).
    origin_country = None

    def __init__(self):
        self._validators = {}  # url -> (etag, last_modified)
        self._lock = threading.Lock()

    def queries(self, profile):
        """Query terms this connector sends for the profile. Feed connectors send none."""
        return []

    def robots_urls(self):
        """URLs checked against robots.txt before a run (when respect_robots is set)."""
        return [getattr(self, "url", "")] if getattr(self, "url", "") else []

    @abstractmethod
    def fetch(self, profile) -> FetchResult:
        ...

    # ---------------------------------------------------------------- HTTP
    def get(self, url, *, params=None, headers=None, conditional=False, session=None):
        """GET with timeout, retry with exponential backoff, and optional ETag/IMS.

        Returns the response (304 included). Raises Throttled on HTTP 429.
        """
        merged = {"User-Agent": USER_AGENT, "Accept-Language": "en-US,en;q=0.9"}
        if headers:
            merged.update(headers)
        if conditional:
            etag, modified = self._validators.get(url, (None, None))
            if etag:
                merged["If-None-Match"] = etag
            if modified:
                merged["If-Modified-Since"] = modified
        getter = (session or requests).get
        delay = 2.0
        for attempt in range(self.retries + 1):
            try:
                response = getter(url, params=params, headers=merged, timeout=self.timeout_s)
            except requests.RequestException:
                if attempt == self.retries:
                    raise
                time.sleep(delay)
                delay *= 2
                continue
            if response.status_code == 429:
                raise Throttled(f"HTTP 429 from {self.name}", 429)
            if response.status_code in RETRY_STATUS and attempt < self.retries:
                time.sleep(delay)
                delay *= 2
                continue
            break
        if response.status_code == 304:
            return response
        response.raise_for_status()
        if "charset" not in (response.headers.get("Content-Type") or "").lower():
            response.encoding = "utf-8"  # these sources are UTF-8; requests would guess Latin-1
        if conditional:
            self._validators[url] = (response.headers.get("ETag"), response.headers.get("Last-Modified"))
        return response


MAX_CATCH_UP_H = 168  # never reach back further than 7 days


def offline_hours(source_name):
    """Hours since this source last fetched successfully (ok or empty), or None if it never has.

    Used after downtime (app stopped, server restart) so connectors with a time filter can reach
    back over the gap instead of only reading the newest page. Needs an app context.
    """
    try:
        from database.models import WatchFetchLog
        row = (WatchFetchLog.query.filter(WatchFetchLog.source_name == source_name,
                                          WatchFetchLog.status.in_(("ok", "empty")))
               .order_by(WatchFetchLog.finished_at.desc()).first())
    except Exception:  # noqa: BLE001 - no app context or table: behave as before
        return None
    if row is None or row.finished_at is None:
        return None
    return max(0.0, (datetime.utcnow() - row.finished_at).total_seconds() / 3600)


def dedupe(items):
    """Keep the first item per URL, preserving order."""
    seen = set()
    kept = []
    for item in items:
        if not item.url or item.url in seen:
            continue
        seen.add(item.url)
        kept.append(item)
    return kept
