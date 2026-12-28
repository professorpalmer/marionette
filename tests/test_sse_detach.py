"""Phase A multi-session: SSE view detach must not cancel an in-flight turn.

Closing EventSource / navigating away used to call _pilot.cancel() (auto) or
gen.close() mid-yield (chat), which aborted the turn. Hermes-style detach keeps
the generator draining so the pilot finishes and releases _busy; only explicit
Stop (/api/session/interrupt) cancels.
"""
from __future__ import annotations

import json
import threading
import time
import urllib.request
from http.server import ThreadingHTTPServer
from unittest.mock import MagicMock, patch

from harness.conversation import ConvEvent

import pytest

pytestmark = pytest.mark.usefixtures("owned_server")


def _server():
    import harness.server as srv
    # Avoid racing module-startup deferred attach with direct _pilot access in
    # these server-global tests. Production turn paths use the same readiness
    # gate before touching a placeholder.
    srv._ensure_active_pilot_ready(timeout=30.0)
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), srv.Handler)
    port = httpd.server_address[1]
    t = threading.Thread(target=httpd.serve_forever, daemon=True)
    t.start()
    return httpd, port, srv


def _post(port, path, body, headers):
    req = urllib.request.Request(
        f"http://127.0.0.1:{port}{path}",
        data=json.dumps(body).encode(),
        headers=headers,
        method="POST",
    )
    return urllib.request.urlopen(req, timeout=10)


def _slow_turn_events(gate: threading.Event, finished: list, n: int = 5):
    """Yield n events, blocking after the first until gate is set (client detached)."""
    try:
        for i in range(n):
            yield ConvEvent("assistant", {"text": f"chunk-{i}"})
            if i == 0:
                # Give the client a chance to read the first frame and close.
                gate.wait(timeout=5.0)
                time.sleep(0.05)
        yield ConvEvent("assistant_done", {"text": "done"})
    finally:
        finished.append(True)


def test_chat_stream_client_disconnect_does_not_cancel_turn(owned_server, monkeypatch):
    """Closing the chat SSE mid-turn must not set _cancel; the turn must finish."""
    first_frame = threading.Event()
    finished = []
    cancel_calls = []

    def send_side_effect(*_a, **_k):
        return _slow_turn_events(first_frame, finished)

    mock_pilot = owned_server._pilot
    monkeypatch.setattr(mock_pilot, "send", MagicMock())
    monkeypatch.setattr(mock_pilot, "cancel", MagicMock())
    monkeypatch.setattr(mock_pilot, "drain_swarm_results", MagicMock(return_value=[]))
    mock_pilot.send.side_effect = send_side_effect
    mock_pilot.drain_swarm_results.return_value = []
    mock_pilot.cancel.side_effect = lambda: cancel_calls.append("cancel")

    with patch("harness.server._pilot_preflight", return_value=None), \
         patch("harness.server._finalize_turn"):
        httpd, port, srv = _server()
        try:
            url = f"http://127.0.0.1:{port}/api/chat?message=hi"
            req = urllib.request.Request(
                url,
                method="GET",
                headers={"X-Harness-Token": srv._TOKEN},
            )
            resp = urllib.request.urlopen(req, timeout=10)
            # Read one SSE frame, then drop the connection (view detach).
            line = resp.readline()
            assert line, "expected at least one SSE frame before detach"
            first_frame.set()
            resp.close()

            # Turn must keep running to completion without cancel().
            deadline = time.time() + 5.0
            while not finished and time.time() < deadline:
                time.sleep(0.05)
            assert finished, "in-flight turn did not finish after UI detach"
            assert not cancel_calls, f"detach must not cancel: {cancel_calls}"
            assert not mock_pilot._cancel.is_set()
        finally:
            first_frame.set()
            httpd.shutdown()



def test_explicit_interrupt_still_cancels():
    """Stop button path: /api/session/interrupt must still cancel the pilot."""
    httpd, port, srv = _server()
    try:
        srv._pilot._cancel.clear()
        assert not srv._pilot._cancel.is_set()
        resp = _post(port, "/api/session/interrupt", {}, {
            "Content-Type": "application/json",
            "X-Harness-Token": srv._TOKEN,
        })
        assert resp.status == 200
        assert json.loads(resp.read().decode()).get("ok") is True
        assert srv._pilot._cancel.is_set()
    finally:
        srv._pilot._cancel.clear()
        httpd.shutdown()
