"""World Monitor: public CDN bootstrap + optional key, never forged browser headers."""
import os
import threading
import time

import requests
from flask import Blueprint, Response, current_app, jsonify, request

from services.parsers import parse_unhcr_population
from services.sources import USER_AGENT, http_get, record_error, record_ok

world_monitor_bp = Blueprint("world_monitor_bp", __name__)

WM_API_BASE = os.getenv("WM_API_BASE", "https://api.worldmonitor.app")
WM_STATIC_BASE = os.getenv("WM_STATIC_BASE", "https://www.worldmonitor.app")
WM_MAPS_BASE = os.getenv("WM_MAPS_BASE", "https://maps.worldmonitor.app")
WM_PM_BASE = os.getenv(
    "WM_PM_BASE",
    "https://pub-8ace9f6a86d74cb2bd5eb1de5590dd9e.r2.dev",
)
UNHCR_POPULATION_URL = "https://api.unhcr.org/population/v1/population/"

FAST_TTL = 10 * 60
SLOW_TTL = 2 * 60 * 60
UNHCR_TTL = 6 * 60 * 60

_SESSION = requests.Session()
_SESSION.headers.update({
    "Accept": "application/json, text/plain, */*",
    "Accept-Encoding": "gzip",
    "User-Agent": USER_AGENT,
})
BOOTSTRAP_ATTEMPTS = 3
BOOTSTRAP_BACKOFF = (5, 15)
BOOTSTRAP_TIMEOUT = 60

_lock = threading.Lock()
_cache = {
    "fast": {"at": 0, "payload": None},
    "slow": {"at": 0, "payload": None},
    "unhcr": {"at": 0, "payload": None},
}


def reset_wm_cache():
    with _lock:
        for bucket in _cache.values():
            bucket["at"] = 0
            bucket["payload"] = None


def _optional_key_headers():
    headers = {}
    token = os.getenv("WM_API_TOKEN")
    if token:
        headers["Authorization"] = f"Bearer {token}"
    api_key = os.getenv("WM_API_KEY")
    if api_key:
        headers["X-WorldMonitor-Key"] = api_key
    return headers


def _bootstrap_url(tier: str) -> str:
    return f"{WM_API_BASE.rstrip('/')}/api/bootstrap?tier={tier}&public=1"


def _fetch_bootstrap_tier(tier: str) -> dict:
    last_error = None
    for attempt in range(BOOTSTRAP_ATTEMPTS):
        try:
            response = _SESSION.get(
                _bootstrap_url(tier),
                headers=_optional_key_headers(),
                timeout=BOOTSTRAP_TIMEOUT,
            )
            response.raise_for_status()
            payload = response.json()
            if not isinstance(payload, dict):
                raise ValueError(f"bootstrap {tier} was not a JSON object")
            return {
                "data": payload.get("data") if isinstance(payload.get("data"), dict) else {},
                "missing": payload.get("missing") if isinstance(payload.get("missing"), list) else [],
            }
        except Exception as error:  # noqa: BLE001
            last_error = error
            if attempt < BOOTSTRAP_ATTEMPTS - 1:
                time.sleep(BOOTSTRAP_BACKOFF[attempt])
    raise last_error


def _cached_tier(tier: str, ttl: int) -> dict:
    now = time.time()
    with _lock:
        hit = _cache[tier]
        if hit["payload"] and now - hit["at"] < ttl:
            return hit["payload"]
    try:
        payload = _fetch_bootstrap_tier(tier)
        with _lock:
            _cache[tier]["payload"] = payload
            _cache[tier]["at"] = time.time()
        return payload
    except Exception as error:
        with _lock:
            stale = _cache[tier]["payload"]
        if stale:
            current_app.logger.warning(f"[WM] {tier} bootstrap failed, serving cache: {error}")
            return stale
        raise


def merge_bootstrap(fast: dict, slow: dict) -> dict:
    data = {}
    data.update(fast.get("data") or {})
    data.update(slow.get("data") or {})
    missing = list(fast.get("missing") or []) + list(slow.get("missing") or [])
    return {"data": data, "missing": missing}


def load_public_bootstrap() -> dict:
    fast = _cached_tier("fast", FAST_TTL)
    slow = _cached_tier("slow", SLOW_TTL)
    merged = merge_bootstrap(fast, slow)
    record_ok("worldmonitor_public", len(merged["data"]))
    return merged


def _forward_static(upstream_base, upstream_path):
    url = f"{upstream_base.rstrip('/')}/{upstream_path.lstrip('/')}"
    qs = request.query_string.decode("utf-8")
    if qs:
        url = f"{url}?{qs}"
    try:
        resp = _SESSION.get(url, timeout=30, stream=True)
    except requests.RequestException as exc:
        current_app.logger.error(f"[WM] {url}: {exc}")
        return jsonify({"error": "upstream_unavailable", "detail": str(exc)}), 502
    skip = {"content-encoding", "content-length", "transfer-encoding", "connection"}
    rh = [(k, v) for k, v in resp.raw.headers.items() if k.lower() not in skip]
    return Response(resp.iter_content(8192), status=resp.status_code, headers=rh)


def _not_available():
    return jsonify({"available": False, "reason": "Not available"}), 200


def _forward_if_keyed(upstream_path, method="GET"):
    """Paid World Monitor routes: only used when WM_API_KEY is set (never required)."""
    if not os.getenv("WM_API_KEY"):
        return _not_available()
    url = f"{WM_API_BASE.rstrip('/')}/{upstream_path.lstrip('/')}"
    qs = request.query_string.decode("utf-8")
    if qs:
        url = f"{url}?{qs}"
    try:
        resp = _SESSION.request(
            method=method,
            url=url,
            headers=_optional_key_headers(),
            json=request.get_json(silent=True) if request.is_json else None,
            timeout=30,
        )
    except requests.RequestException as exc:
        return jsonify({"available": False, "reason": "Not available", "detail": str(exc)}), 200
    ct = resp.headers.get("Content-Type", "")
    if "json" in ct:
        try:
            return jsonify(resp.json()), resp.status_code
        except ValueError:
            pass
    return Response(resp.content, status=resp.status_code, content_type=ct)


@world_monitor_bp.route("/bootstrap", methods=["GET"])
def wm_bootstrap():
    try:
        return jsonify(load_public_bootstrap())
    except Exception as error:  # noqa: BLE001
        record_error("worldmonitor_public", error)
        return jsonify({"error": "upstream_unavailable", "detail": str(error)[:200], "data": {}, "missing": []}), 502


@world_monitor_bp.route("/displacement/summary", methods=["GET"])
def wm_displacement():
    now = time.time()
    with _lock:
        hit = _cache["unhcr"]
        if hit["payload"] and now - hit["at"] < UNHCR_TTL:
            return jsonify(hit["payload"])
    try:
        year = time.gmtime().tm_year
        response = http_get(UNHCR_POPULATION_URL, params={"limit": 80, "year": year}, timeout=25)
        countries = parse_unhcr_population(response.json())
        if not countries:
            response = http_get(UNHCR_POPULATION_URL, params={"limit": 80, "year": year - 1}, timeout=25)
            countries = parse_unhcr_population(response.json())
        payload = {"summary": {"countries": countries, "source": "UNHCR"}, "available": True}
        record_ok("unhcr_population", len(countries))
        with _lock:
            _cache["unhcr"]["payload"] = payload
            _cache["unhcr"]["at"] = time.time()
        return jsonify(payload)
    except Exception as error:  # noqa: BLE001
        record_error("unhcr_population", error)
        with _lock:
            stale = _cache["unhcr"]["payload"]
        if stale:
            return jsonify(stale)
        return jsonify({"available": False, "reason": "Not available", "summary": {"countries": []}}), 200


@world_monitor_bp.route("/conflict/events", methods=["GET"])
def wm_conflict_events():
    return _forward_if_keyed("/api/conflict/v1/list-acled-events")


@world_monitor_bp.route("/economic/macro-signals", methods=["GET"])
def wm_macro():
    return _forward_if_keyed("/api/economic/v1/get-macro-signals")


@world_monitor_bp.route("/economic/energy-prices", methods=["GET"])
def wm_energy():
    return _forward_if_keyed("/api/economic/v1/get-energy-prices")


@world_monitor_bp.route("/military/flights", methods=["GET"])
def wm_mil_flights():
    return _forward_if_keyed("/api/military-flights")


@world_monitor_bp.route("/military/usni-fleet", methods=["GET"])
def wm_usni():
    return _forward_if_keyed("/api/military/v1/get-usni-fleet-report")


@world_monitor_bp.route("/intelligence/pizzint", methods=["GET"])
def wm_pizzint():
    return _forward_if_keyed("/api/intelligence/v1/get-pizzint-status")


@world_monitor_bp.route("/news/feed-digest", methods=["GET"])
def wm_news():
    return _forward_if_keyed("/api/news/v1/list-feed-digest")


@world_monitor_bp.route("/telegram-feed", methods=["GET"])
def wm_telegram():
    return _forward_if_keyed("/api/telegram-feed")


@world_monitor_bp.route("/signals/gpsjam", methods=["GET"])
def wm_gpsjam():
    return _forward_if_keyed("/api/gpsjam")


@world_monitor_bp.route("/signals/oref-alerts", methods=["GET"])
def wm_oref():
    return _forward_if_keyed("/api/oref-alerts")


@world_monitor_bp.route("/climate/anomalies", methods=["GET"])
def wm_climate():
    return _forward_if_keyed("/api/climate/v1/list-climate-anomalies")


@world_monitor_bp.route("/static/countries", methods=["GET"])
def wm_countries():
    return _forward_static(WM_STATIC_BASE, "/data/countries.geojson")


@world_monitor_bp.route("/static/boundary-overrides", methods=["GET"])
def wm_boundaries():
    return _forward_static(WM_MAPS_BASE, "/country-boundary-overrides.geojson")


@world_monitor_bp.route("/static/planet-tiles", methods=["GET"])
def wm_tiles():
    return _forward_static(WM_PM_BASE, "/planet.pmtiles")
