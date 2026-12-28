"""Hermetic tests for the opt-in Chrome browser relay."""
from __future__ import annotations

from pathlib import Path

import pytest

import harness.browser_relay as relay
from harness.api.browser import get_browser_relay, post_browser_relay


ROOT = Path(__file__).resolve().parents[1]
EXT = ROOT / "extensions" / "browser-relay"


@pytest.fixture(autouse=True)
def _reset_relay(monkeypatch):
    monkeypatch.delenv("PM_BROWSER_RELAY", raising=False)
    relay.clear_snapshot()
    yield
    relay.clear_snapshot()



def test_normalize_rejects_non_http_and_missing_url():
    assert relay.normalize_message({"title": "x"})[1] == "url is required"
    assert "http(s)" in relay.normalize_message({"url": "chrome://settings"})[1]
    assert "unsupported" in relay.normalize_message({"kind": "click", "url": "https://x"})[1]
    assert "JSON object" in relay.normalize_message([])[1]


def test_optional_text_truncated(monkeypatch):
    monkeypatch.setenv("PM_BROWSER_RELAY", "true")
    payload, err = relay.record_message(
        {"url": "http://localhost/", "title": "L", "text": "Z" * (relay.MAX_TEXT_CHARS + 50)}
    )
    assert err == ""
    assert payload["text"] is not None
    assert len(payload["text"]) == relay.MAX_TEXT_CHARS



def test_api_off_returns_403_and_empty_get():
    status, body = post_browser_relay({"url": "https://example.com", "title": "t"})
    assert status == 403
    assert body["enabled"] is False
    gstatus, gbody = get_browser_relay()
    assert gstatus == 200
    assert gbody["enabled"] is False
    assert gbody["snapshot"] is None


def test_api_records_when_enabled(monkeypatch):
    monkeypatch.setenv("PM_BROWSER_RELAY", "yes")
    status, body = post_browser_relay(
        {"url": "https://example.com/a", "title": "A", "text": "body"}
    )
    assert status == 200
    assert body["ok"] is True
    assert body["snapshot"]["title"] == "A"
    _, listed = get_browser_relay()
    assert listed["enabled"] is True
    assert listed["snapshot"]["url"] == "https://example.com/a"
