"""All GDELT HTTP traffic goes through one lock so we never burst the 1-req/5s cap."""
import threading
import time

import requests

from services.sources import USER_AGENT

GDELT_DOC_URL = "https://api.gdeltproject.org/api/v2/doc/doc"
MIN_GAP_SECONDS = 6
ARTICLE_INTERVAL_SECONDS = 15 * 60
VOLUME_TTL_SECONDS = 30 * 60
BACKOFF_SECONDS = 15 * 60          # first back-off after an HTTP 429
MAX_BACKOFF_SECONDS = 2 * 60 * 60  # repeated 429s double the wait up to this cap

_lock = threading.Lock()
_last_call_at = 0.0
_backoff_until = 0.0
_last_article_at = 0.0
_backoff_level = 0  # consecutive 429s; reset by the first successful call


def reset_gdelt_throttle():
    global _last_call_at, _backoff_until, _last_article_at, _backoff_level
    with _lock:
        _last_call_at = 0.0
        _backoff_until = 0.0
        _last_article_at = 0.0
        _backoff_level = 0


def current_backoff_seconds(level=None):
    """15 min, 30, 60, 120, then capped: a fixed 15 min kept re-hitting the limit every cycle."""
    level = _backoff_level if level is None else level
    return min(BACKOFF_SECONDS * (2 ** max(level, 0)), MAX_BACKOFF_SECONDS)


def articles_are_fresh(now=None) -> bool:
    now = time.time() if now is None else now
    return (now - _last_article_at) < ARTICLE_INTERVAL_SECONDS and _last_article_at > 0


def mark_articles_fetched(now=None) -> None:
    global _last_article_at
    _last_article_at = time.time() if now is None else now


def gdelt_get(params, timeout: int = 25):
    """GET the GDELT DOC API. On HTTP 429, back off (15 min, doubling to 2 h; no retry)."""
    global _last_call_at, _backoff_until, _backoff_level
    with _lock:
        now = time.time()
        if now < _backoff_until:
            raise requests.HTTPError(
                f"GDELT backing off for {int(_backoff_until - now)}s after HTTP 429"
            )
        wait = MIN_GAP_SECONDS - (now - _last_call_at)
        if wait > 0:
            time.sleep(wait)
        response = requests.get(
            GDELT_DOC_URL,
            params=params,
            headers={"User-Agent": USER_AGENT, "Accept": "application/json"},
            timeout=timeout,
        )
        _last_call_at = time.time()
        if response.status_code == 429:
            _backoff_until = time.time() + current_backoff_seconds()
            _backoff_level += 1
            response.raise_for_status()
        response.raise_for_status()
        _backoff_level = 0
        return response
