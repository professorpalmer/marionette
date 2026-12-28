"""Hermetic tests for mid-turn SSE reattach ring-buffer retain/replay.

Python 3.9 safe. Does not touch the live EventSource path in test_streaming.py.
"""
from __future__ import annotations

import json
import threading
import time
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from types import SimpleNamespace

import harness.server as server


def _api_server():
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
    port = httpd.server_address[1]
    t = threading.Thread(target=httpd.serve_forever, daemon=True)
    t.start()
    return httpd, port


def _get(port, path, token=None):
    headers = {}
    if token:
        headers["X-Harness-Token"] = token
    req = urllib.request.Request(
        "http://127.0.0.1:%s%s" % (port, path),
        headers=headers,
        method="GET",
    )
    return urllib.request.urlopen(req, timeout=10)



def test_sse_pump_retains_events_after_detach():
    """Detached pump keeps draining and retains frames in the ring."""
    from types import MethodType

    server._sse_ring_clear_for_tests()
    ring = server.SseEventRing("sess-pump", generation=1, cap=32, ttl=60.0)

    events = [
        SimpleNamespace(kind="token", data={"t": "a"}, turn=1),
        SimpleNamespace(kind="token", data={"t": "b"}, turn=1),
        SimpleNamespace(kind="assistant_done", data={}, turn=1),
    ]

    class _FakeWfile:
        def __init__(self):
            self.writes = []

        def write(self, payload):
            if len(self.writes) >= 1:
                raise BrokenPipeError("detach")
            self.writes.append(payload)

        def flush(self):
            pass

    handler = SimpleNamespace(wfile=_FakeWfile())
    handler._sse_write = MethodType(server.Handler._sse_write, handler)
    handler._sse_pump = MethodType(server.Handler._sse_pump, handler)

    detached = handler._sse_pump(
        iter(events),
        lambda ev: ("data: %s\n\n" % json.dumps({"kind": ev.kind})).encode(),
        ring=ring,
    )
    assert detached is True
    payload = ring.since(0)
    kinds = [e["kind"] for e in payload["events"]]
    assert kinds.count("token") == 2
    assert "assistant_done" in kinds
    assert "done" in kinds
    assert payload["retained"] >= 3


def test_api_chat_events_replay_endpoint():
    server._sse_ring_clear_for_tests()
    ring = server._sse_ring_begin("sess-api")
    ring.append("token", {"text": "hi"})
    ring.append("action_result", {"ok": True})

    httpd, port = _api_server()
    try:
        # Missing token -> 403
        try:
            _get(port, "/api/chat/events?session=sess-api&since=0")
            assert False, "expected 403"
        except urllib.error.HTTPError as e:
            assert e.code == 403

        body = json.loads(
            _get(
                port,
                "/api/chat/events?session=sess-api&since=1&generation=%d" % ring.generation,
                token=server._TOKEN,
            ).read().decode()
        )
        assert body["ok"] is True
        assert body.get("missed") is False
        assert body.get("available") is True
        assert body["session_id"] == "sess-api"
        assert body["generation"] == ring.generation
        assert len(body["events"]) == 1
        assert body["events"][0]["kind"] == "action_result"

        empty_sess = json.loads(
            _get(
                port,
                "/api/chat/events?session=no-such&since=0",
                token=server._TOKEN,
            ).read().decode()
        )
        assert empty_sess["ok"] is False
        assert empty_sess["code"] == "ring_miss"
        assert empty_sess["missed"] is True
        assert empty_sess["available"] is False
        assert empty_sess["events"] == []
        assert empty_sess["cursor"] == 0

        # Stale generation must not look like a successful empty replay.
        stale = json.loads(
            _get(
                port,
                "/api/chat/events?session=sess-api&since=0&generation=%d"
                % (ring.generation + 99),
                token=server._TOKEN,
            ).read().decode()
        )
        assert stale["ok"] is False
        assert stale["code"] == "generation_mismatch"
        assert stale["missed"] is True
        assert stale["available"] is False
        assert stale["events"] == []
        assert stale["generation"] == ring.generation
    finally:
        httpd.shutdown()



def test_api_chat_events_cursor_gap_after_cap_prune():
    """Cap prune holes return cursor_gap — never ok:true with skipped cursors."""
    server._sse_ring_clear_for_tests()
    ring = server._sse_ring_begin("sess-gap")
    # Override cap on the live ring so five appends leave a hole after since=1.
    ring.cap = 3
    for i in range(5):
        ring.append("token", {"i": i})

    httpd, port = _api_server()
    try:
        body = json.loads(
            _get(
                port,
                "/api/chat/events?session=sess-gap&since=1&generation=%d" % ring.generation,
                token=server._TOKEN,
            ).read().decode()
        )
        assert body["ok"] is False
        assert body["code"] == "cursor_gap"
        assert body["missed"] is True
        assert body["available"] is False
        assert body["events"] == []
        assert body["generation"] == ring.generation
        assert body["cursor"] == 5
        assert body["retained"] == 3

        # Contiguous since still replays successfully.
        ok = json.loads(
            _get(
                port,
                "/api/chat/events?session=sess-gap&since=2&generation=%d" % ring.generation,
                token=server._TOKEN,
            ).read().decode()
        )
        assert ok["ok"] is True
        assert ok.get("missed") is False
        assert [e["cursor"] for e in ok["events"]] == [3, 4, 5]
    finally:
        httpd.shutdown()



def test_usage_response_cache_ttl_hit(monkeypatch):
    # _usage_cache_get bypasses under PYTEST_CURRENT_TEST; clear it so this
    # unit test can exercise the real TTL hit/miss path.
    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
    server._usage_cache_clear_for_tests()
    payload = {"session": {"tokens_used": 1}, "jobs": []}
    server._usage_cache_put("k1", payload)
    assert server._usage_cache_get("k1") == payload
    # Expire by rewriting with past expiry via lock internals.
    with server._usage_response_lock:
        server._usage_response_cache["k1"] = (time.monotonic() - 1.0, payload)
    assert server._usage_cache_get("k1") is None



def test_sse_ring_hard_max_force_evicts_pinned(monkeypatch):
    """Past the hard ceiling, even pinned rings are force-evicted (oldest first)."""
    from harness.api import sse as sse_mod

    server._sse_ring_clear_for_tests()
    monkeypatch.setattr(sse_mod, "_SSE_RING_MAX_SESSIONS", 1)
    monkeypatch.setattr(sse_mod, "_SSE_RING_HARD_MAX_SESSIONS", 2)

    a = sse_mod._sse_ring_begin("a")
    a.pinned = True
    b = sse_mod._sse_ring_begin("b")
    b.pinned = True
    assert len(sse_mod._sse_rings) == 2
    sse_mod._sse_ring_begin("c")
    assert len(sse_mod._sse_rings) <= 2
    assert sse_mod._sse_ring_lookup("a") is None
    assert sse_mod._sse_ring_lookup("c") is not None
    server._sse_ring_clear_for_tests()
