"""Unit tests for recycle_mcp. Run with: uv run --group dev pytest"""

from __future__ import annotations

import json
from datetime import date, timedelta

import pytest

import recycle_mcp as r


def _write(tmp_path, data):
    p = tmp_path / "config.json"
    p.write_text(json.dumps(data), encoding="utf-8")
    return p


GOOD = {"postcode": "9000", "city": "Gent", "street": "Veldstraat", "house_number": "12A"}


def test_load_config_defaults(tmp_path):
    cfg = r.load_config(_write(tmp_path, GOOD))
    assert cfg["language"] == "nl"
    assert cfg["lookahead_days"] == 90
    assert cfg["cache_ttl_seconds"] == 3600


def test_load_config_missing_file(tmp_path):
    with pytest.raises(r.ConfigError, match="not found"):
        r.load_config(tmp_path / "nope.json")


def test_load_config_invalid_json(tmp_path):
    p = tmp_path / "config.json"
    p.write_text("{", encoding="utf-8")
    with pytest.raises(r.ConfigError, match="not valid JSON"):
        r.load_config(p)


def test_load_config_missing_fields(tmp_path):
    with pytest.raises(r.ConfigError, match="street"):
        r.load_config(_write(tmp_path, {"postcode": "9000", "city": "Gent"}))


def test_load_config_bad_language(tmp_path):
    with pytest.raises(r.ConfigError, match="Unsupported language"):
        r.load_config(_write(tmp_path, {**GOOD, "language": "xx"}))


def test_load_config_needs_house_number(tmp_path):
    bad = {k: v for k, v in GOOD.items() if k != "house_number"}
    with pytest.raises(r.ConfigError, match="house_number"):
        r.load_config(_write(tmp_path, bad))


def test_redact_removes_address_values():
    cfg = {"street": "Veldstraat", "postcode": "9000", "city": "Gent"}
    msg = "404 for url: https://x/streets?q=veldstraat&zipcodes=42 in Gent"
    out = r._redact(msg, cfg)
    assert "veldstraat" not in out.lower()
    assert "Gent" not in out
    assert "zipcodes=[ADDRESS]" in out


def test_mask_address_and_config():
    cfg = {**GOOD, "language": "nl", "lat": 1, "lon": 2}
    assert set(r._mask_address(cfg).values()) == {"[ADDRESS]"}
    masked = r._mask_config(cfg)
    assert masked["street"] == "[ADDRESS]" and masked["language"] == "nl"
    assert masked["lat"] == "[ADDRESS]"


def test_format_human_empty_languages():
    assert "Geen" in r._format_human([], "nl")
    assert "No collections" in r._format_human([], "en")


def test_format_human_upcoming_and_past():
    today = date.today()
    items = [
        {"date": (today - timedelta(days=2)).isoformat(), "fraction": "GFT",
         "is_night": False, "is_cancelled": False},
        {"date": (today + timedelta(days=2)).isoformat(), "fraction": "PMD",
         "is_night": True, "is_cancelled": False, "replaces_date": "2026-01-01"},
    ]
    text = r._format_human(items, "en")
    assert "Upcoming collections (1)" in text and "PMD" in text and "🌙" in text
    assert "replaces 2026-01-01" in text and "GFT" in text


def test_get_next_pickup_skips_past_and_cancelled():
    today = date.today()
    client = r.RecycleClient({"cache_ttl_seconds": 3600})
    client._cache = [
        {"date": (today - timedelta(days=1)).isoformat(), "fraction": "old", "is_cancelled": False},
        {"date": today.isoformat(), "fraction": "cancelled", "is_cancelled": True},
        {"date": (today + timedelta(days=3)).isoformat(), "fraction": "PMD", "is_cancelled": False},
    ]
    client._cache_at = r.datetime.now()
    assert client.get_next_pickup()["fraction"] == "PMD"


def test_get_next_pickup_none():
    client = r.RecycleClient({"cache_ttl_seconds": 3600})
    client._cache, client._cache_at = [], r.datetime.now()
    assert client.get_next_pickup() is None


class _Resp:
    def __init__(self, data):
        self._d = data

    def raise_for_status(self):
        pass

    def json(self):
        return self._d


class _Session:
    """Fake requests.Session answering the four RecycleApp calls."""

    def __init__(self, ts):
        self.ts = ts
        self.headers = {}

    def get(self, url, params=None, timeout=None):
        if url.endswith("app.settings.json"):
            return _Resp({"API": "https://api.example"})
        if url.endswith("/zipcodes"):
            return _Resp({"items": [{"id": 7, "names": [{"nl": "Gent"}]}]})
        return _Resp({"items": [
            {"timestamp": self.ts, "fraction": {"name": {"nl": "PMD"}}, "exception": {}},
            {"timestamp": self.ts, "fraction": {"name": {"nl": "Nachtronde"}},
             "exception": {"cancelled": True}},
            {"timestamp": self.ts, "fraction": {"name": {"nl": "Papier"}},
             "exception": {"replacedBy": {"id": 1}}},
            {"timestamp": "", "fraction": {"name": {"nl": "skip"}}},
        ]})

    def post(self, url, params=None, timeout=None):
        return _Resp({"items": [{"id": 9, "names": {"nl": "Veldstraat"}}]})


def test_fetch_collections_parses_and_filters():
    client = r.RecycleClient({**GOOD, "language": "nl", "lookahead_days": 90,
                              "lookback_days": 7, "cache_ttl_seconds": 3600})
    client._session = _Session("2026-12-20T00:00:00.000Z")
    out = client._fetch_collections()
    assert [c["fraction"] for c in out] == ["PMD", "Nachtronde"]  # replaced + empty dropped
    assert out[1]["is_night"] and out[1]["is_cancelled"]


def test_fetch_unknown_city_raises():
    client = r.RecycleClient({**GOOD, "city": "Nergens", "language": "nl",
                              "lookahead_days": 1, "lookback_days": 1, "cache_ttl_seconds": 1})
    client._session = _Session("2026-12-20T00:00:00Z")
    with pytest.raises(ValueError, match="city not found"):
        client._fetch_collections()


def test_tool_catalogue_is_complete_and_read_only():
    tools = r._recycle_tools()
    assert [t.name for t in tools] == ["get_collections", "get_next_pickup", "get_config_summary"]
    for t in tools:
        assert len(t.description) > 150
        assert t.annotations.read_only_hint is True
        assert t.input_schema["additionalProperties"] is False


def test_config_from_environment(tmp_path, monkeypatch):
    for k, v in GOOD.items():
        monkeypatch.setenv(k, v)
    cfg = r.load_config(tmp_path / "missing.json")
    assert cfg["street"] == "Veldstraat" and cfg["language"] == "nl"


def test_env_incomplete_still_errors(tmp_path, monkeypatch):
    for k in ("postcode", "city", "street", "house_number"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("postcode", "9000")
    with pytest.raises(r.ConfigError, match="not found"):
        r.load_config(tmp_path / "missing.json")
