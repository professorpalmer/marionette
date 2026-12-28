"""Hermetic collab web presence: heartbeat, list, expire stale."""

from __future__ import annotations

from harness.api.collab_presence import get_presence, post_presence_heartbeat
from harness.collab_presence import DEFAULT_TTL_SECONDS



def test_http_heartbeat_and_get_round_trip():
    status, payload = post_presence_heartbeat(
        {"session_id": "sess-web", "id": "u1", "label": "Cary"}
    )
    assert status == 200
    assert payload["ok"] is True
    assert payload["peer"]["id"] == "u1"
    assert payload["peer"]["label"] == "Cary"
    assert payload["ttl"] == DEFAULT_TTL_SECONDS
    st, listed = get_presence({"session_id": "sess-web"})
    assert st == 200
    assert listed["session_id"] == "sess-web"
    assert len(listed["peers"]) == 1
    assert listed["peers"][0]["id"] == "u1"


def test_http_rejects_missing_ids():
    st, body = post_presence_heartbeat({"label": "nope"})
    assert st == 400
    assert "session_id" in body["error"]
    st, body = post_presence_heartbeat({"session_id": "s"})
    assert st == 400
    assert body["error"] == "id is required"
    st, body = get_presence({})
    assert st == 400
