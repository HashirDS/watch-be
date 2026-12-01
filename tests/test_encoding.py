from datetime import datetime

import requests

from database.models import TrendPoint
from services import live_sources, parsers, sources
from services.live_sources import store_points

URDU = "#پاکستان_زندہ_باد"
GARBLED = URDU.encode("utf-8").decode("latin-1")


def _response(body: bytes, content_type: str) -> requests.Response:
    """A real requests.Response, as returned for a page with the given Content-Type."""
    response = requests.Response()
    response.status_code = 200
    response._content = body
    response.headers["Content-Type"] = content_type
    response.encoding = requests.utils.get_encoding_from_headers(response.headers)
    return response


def test_http_get_reads_urdu_pages_as_utf8(monkeypatch):
    page = f"<span>{URDU}</span>".encode("utf-8")
    monkeypatch.setattr(sources.requests, "get", lambda *a, **k: _response(page, "text/html"))
    text = sources.http_get("https://example.test/").text
    assert URDU in text and "Ù" not in text


def test_http_get_respects_a_declared_charset(monkeypatch):
    page = "café".encode("latin-1")
    monkeypatch.setattr(sources.requests, "get",
                        lambda *a, **k: _response(page, "text/html; charset=ISO-8859-1"))
    assert sources.http_get("https://example.test/").text == "café"


def test_fix_mojibake_repairs_only_broken_text():
    assert parsers.fix_mojibake(GARBLED) == URDU
    assert parsers.fix_mojibake(URDU) == URDU
    assert parsers.fix_mojibake("#PakMineralsInvestmentForum") == "#PakMineralsInvestmentForum"
    assert parsers.fix_mojibake("café") == "café"
    assert parsers.fix_mojibake("") == "" and parsers.fix_mojibake(None) is None


def test_stored_garbled_topics_are_repaired_once(app):
    store_points("x_volume", [{"topic": GARBLED, "volume": 5}, {"topic": "#English", "volume": 1}],
                 captured_at=datetime(2026, 11, 12, 8, 0))
    assert live_sources.repair_stored_topics() == 1
    assert {p.topic for p in TrendPoint.query.all()} == {URDU, "#English"}
    assert live_sources.repair_stored_topics() == 0
