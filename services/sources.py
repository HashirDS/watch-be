"""Shared HTTP helper + a small registry that records the health of every data source."""
import threading
from datetime import datetime

import requests

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

_lock = threading.Lock()
_status = {}


def record_ok(name: str, items: int = 0) -> None:
    with _lock:
        entry = _status.setdefault(name, {"ok_count": 0, "error_count": 0})
        entry.update({
            "status": "ok" if items else "empty",
            "items": int(items),
            "last_success": datetime.utcnow().isoformat() + "Z",
            "last_error": None if items else "source returned no items",
        })
        entry["ok_count"] += 1


def record_error(name: str, error) -> None:
    with _lock:
        entry = _status.setdefault(name, {"ok_count": 0, "error_count": 0})
        entry.update({
            "status": "error",
            "last_error": str(error)[:300],
            "last_error_at": datetime.utcnow().isoformat() + "Z",
        })
        entry["error_count"] += 1


def record_status(name: str, status: str, items: int = 0, error=None) -> None:
    """For sources that know more states than ok/error (throttled, skipped).

    record_ok/record_error above are unchanged; existing collectors keep using them.
    """
    if status == "error":
        record_error(name, error or "error")
        return
    if status in ("ok", "empty") and not error:
        record_ok(name, items)
        return
    with _lock:
        entry = _status.setdefault(name, {"ok_count": 0, "error_count": 0})
        entry.update({
            "status": status,
            "items": int(items),
            "last_error": str(error)[:300] if error else None,
            "last_checked": datetime.utcnow().isoformat() + "Z",
        })
        if status == "ok":
            entry["ok_count"] += 1
            entry["last_success"] = entry["last_checked"]


def snapshot() -> dict:
    with _lock:
        return {name: dict(values) for name, values in sorted(_status.items())}


def reset() -> None:
    with _lock:
        _status.clear()


def http_get(url: str, *, params=None, headers=None, timeout: int = 15):
    """GET with a browser-like User-Agent and a timeout. Raises on HTTP errors."""
    merged = {"User-Agent": USER_AGENT, "Accept-Language": "en-US,en;q=0.9"}
    if headers:
        merged.update(headers)
    response = requests.get(url, params=params, headers=merged, timeout=timeout)
    response.raise_for_status()
    # A page served without a charset makes `requests` assume Latin-1, which turns
    # Urdu text into "Ù¾Ø§Ú©..." garbage. These sources are all UTF-8.
    if "charset" not in response.headers.get("Content-Type", "").lower():
        response.encoding = "utf-8"
    return response
