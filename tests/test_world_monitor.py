from api.world_monitor import merge_bootstrap, reset_wm_cache
from services.parsers import parse_unhcr_population

FAST_SAMPLE = {
    "data": {
        "earthquakes": {"earthquakes": [{"magnitude": 5.1, "place": "Hindu Kush"}]},
        "insights": {"worldBrief": "Quiet day", "topStories": []},
        "macroSignals": {"verdict": "RISK_ON", "signals": []},
        "commodityQuotes": {"quotes": [{"name": "Brent", "price": 80}]},
        "shippingRates": {"rates": []},
        "chokepoints": {"chokepoints": [{"name": "Hormuz", "status": "ok"}]},
        "outages": {"outages": []},
        "weatherAlerts": {"alerts": []},
        "iranEvents": {"events": []},
        "riskScores": {"ciiScores": []},
        "predictions": {"geopolitical": []},
    },
    "missing": [],
}

SLOW_SAMPLE = {
    "data": {
        "climateAnomalies": {"anomalies": [{"zone": "Sahel", "severity": "ANOMALY_SEVERITY_MODERATE"}]},
        "ucdpEvents": {"events": [{"id": "u1"}]},
        "unrestEvents": {"events": [{"id": "r1"}]},
        "naturalEvents": {"events": []},
        "wildfires": {"fires": []},
        "bisPolicy": {"rates": []},
        "bisExchange": {"rates": []},
        "iranEvents": {"events": [{"title": "slow-only event"}]},
    },
    "missing": ["paidOnly"],
}

UNHCR_SAMPLE = {
    "page": 1,
    "items": [
        {"year": 2026, "coa_name": "-", "coa_iso": "-", "refugees": 100, "asylum_seekers": 0},
        {"year": 2026, "coa_name": "Pakistan", "coa_iso": "PAK", "refugees": "1500", "asylum_seekers": "200", "idps": 50},
        {"year": 2026, "coa_name": "Iran", "coa_iso": "IRN", "refugees": 800, "asylum_seekers": 0},
    ],
}


def test_merge_bootstrap_slow_overrides_same_key():
    merged = merge_bootstrap(FAST_SAMPLE, SLOW_SAMPLE)
    assert "earthquakes" in merged["data"] and "climateAnomalies" in merged["data"]
    assert merged["data"]["iranEvents"]["events"][0]["title"] == "slow-only event"
    assert "paidOnly" in merged["missing"]
    assert len(merged["data"]) == len(FAST_SAMPLE["data"]) + len(SLOW_SAMPLE["data"]) - 1


def test_bootstrap_endpoint_merges_mocked_public_feeds(client, auth, monkeypatch):
    reset_wm_cache()
    calls = []

    class _Resp:
        def __init__(self, payload):
            self._payload = payload
        def raise_for_status(self):
            return None
        def json(self):
            return self._payload

    def fake_get(url, **kwargs):
        calls.append(url)
        if "tier=fast" in url:
            return _Resp(FAST_SAMPLE)
        if "tier=slow" in url:
            return _Resp(SLOW_SAMPLE)
        raise AssertionError(url)

    import api.world_monitor as wm
    monkeypatch.setattr(wm._SESSION, "get", fake_get)
    body = client.get("/api/world-monitor/bootstrap", headers=auth).get_json()
    assert body["data"]["earthquakes"]["earthquakes"][0]["place"] == "Hindu Kush"
    assert body["data"]["climateAnomalies"]["anomalies"][0]["zone"] == "Sahel"
    assert any("tier=fast" in u and "public=1" in u for u in calls)
    assert any("tier=slow" in u and "public=1" in u for u in calls)

    calls.clear()
    again = client.get("/api/world-monitor/bootstrap", headers=auth).get_json()
    assert again["data"]["macroSignals"]["verdict"] == "RISK_ON"
    assert calls == []  # served from memory cache


def test_bootstrap_serves_last_good_copy_when_upstream_fails(client, auth, monkeypatch):
    reset_wm_cache()
    import api.world_monitor as wm

    class _Resp:
        def __init__(self, payload):
            self._payload = payload
        def raise_for_status(self):
            return None
        def json(self):
            return self._payload

    def ok_then_fail(url, **kwargs):
        if getattr(ok_then_fail, "n", 0) >= 2:
            raise wm.requests.ConnectionError("down")
        ok_then_fail.n = getattr(ok_then_fail, "n", 0) + 1
        return _Resp(FAST_SAMPLE if "fast" in url else SLOW_SAMPLE)

    monkeypatch.setattr(wm._SESSION, "get", ok_then_fail)
    first = client.get("/api/world-monitor/bootstrap", headers=auth)
    assert first.status_code == 200
    wm._cache["fast"]["at"] = 0
    wm._cache["slow"]["at"] = 0
    second = client.get("/api/world-monitor/bootstrap", headers=auth)
    assert second.status_code == 200
    assert second.get_json()["data"]["insights"]["worldBrief"] == "Quiet day"


def test_bootstrap_retries_then_succeeds(client, auth, monkeypatch):
    reset_wm_cache()
    import api.world_monitor as wm
    sleeps = []
    monkeypatch.setattr(wm.time, "sleep", lambda seconds: sleeps.append(seconds))

    class _Resp:
        def __init__(self, payload):
            self._payload = payload
        def raise_for_status(self):
            return None
        def json(self):
            return self._payload

    def flaky(url, **kwargs):
        assert kwargs.get("timeout") == 60
        n = getattr(flaky, "n", 0)
        flaky.n = n + 1
        if n < 2:
            raise wm.requests.ConnectionError("reset")
        return _Resp(FAST_SAMPLE if "fast" in url else SLOW_SAMPLE)

    monkeypatch.setattr(wm._SESSION, "get", flaky)
    body = client.get("/api/world-monitor/bootstrap", headers=auth).get_json()
    assert body["data"]["earthquakes"]["earthquakes"][0]["place"] == "Hindu Kush"
    assert sleeps[:2] == [5, 15]


def test_paid_world_monitor_routes_are_hidden_without_a_key(client, auth, monkeypatch):
    monkeypatch.delenv("WM_API_KEY", raising=False)
    body = client.get("/api/world-monitor/military/flights", headers=auth).get_json()
    assert body == {"available": False, "reason": "Not available"}
    assert client.get("/api/world-monitor/telegram-feed", headers=auth).status_code == 200


def test_proxy_catch_all_is_gone(client, auth):
    assert client.get("/api/world-monitor/proxy/bootstrap", headers=auth).status_code == 404


def test_unhcr_population_parser_skips_global_dash_rows():
    rows = parse_unhcr_population(UNHCR_SAMPLE)
    assert [r["name"] for r in rows] == ["Pakistan", "Iran"]
    assert rows[0]["totalDisplaced"] == 1750
    assert parse_unhcr_population(None) == []


def test_displacement_endpoint_uses_unhcr_sample(client, auth, monkeypatch):
    reset_wm_cache()

    class _Resp:
        def json(self):
            return UNHCR_SAMPLE

    import api.world_monitor as wm
    monkeypatch.setattr(wm, "http_get", lambda *a, **k: _Resp())
    body = client.get("/api/world-monitor/displacement/summary", headers=auth).get_json()
    assert body["available"] is True
    assert body["summary"]["countries"][0]["name"] == "Pakistan"
