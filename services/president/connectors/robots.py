"""robots.txt guard for feed and HTML connectors (documented APIs are not crawled pages).

Cached per host for 24 hours. A robots.txt that cannot be fetched (network error, 4xx) is
treated as "no rules", which is the usual crawler convention; a 5xx answer disallows.
"""
import os
import threading
import time
import urllib.robotparser
from urllib.parse import urlparse

import requests

from services.sources import USER_AGENT

TTL_S = 24 * 3600
_cache = {}
_lock = threading.Lock()


def enabled():
    return os.getenv("PRESIDENT_RESPECT_ROBOTS", "true").strip().lower() not in {"0", "false", "no", "off"}


def _parser_for(root):
    with _lock:
        hit = _cache.get(root)
        if hit and time.time() - hit[0] < TTL_S:
            return hit[1]
    parser = urllib.robotparser.RobotFileParser()
    try:
        response = requests.get(root + "/robots.txt", headers={"User-Agent": USER_AGENT}, timeout=15)
        if response.status_code >= 500:
            parser.disallow_all = True
        elif response.status_code == 200:
            parser.parse(response.text.splitlines())
        else:
            parser.parse([])
    except Exception:  # noqa: BLE001 - unreachable robots.txt means no rules
        parser.parse([])
    with _lock:
        _cache[root] = (time.time(), parser)
    return parser


def allowed(url):
    """True when robots.txt lets both '*' and our user agent fetch url."""
    parts = urlparse(url)
    parser = _parser_for(f"{parts.scheme}://{parts.netloc}")
    return parser.can_fetch("*", url) and parser.can_fetch(USER_AGENT, url)


def clear():
    with _lock:
        _cache.clear()
