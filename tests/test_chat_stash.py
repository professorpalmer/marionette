"""Tests for the chat/autopilot message stash -- the fix for a real data-loss
bug: a large paste rides in the SSE GET's URL query string (EventSource is
GET-only), which can exceed the HTTP request-line limit and get silently
dropped. POST /api/chat/stash lets the client hand the payload over out of
band and reference it from the GET stream via a short ?mid= id instead.
"""
import json
import pytest
import threading
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from unittest.mock import MagicMock, patch


def _server():
    import harness.server as srv
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), srv.Handler)
    port = httpd.server_address[1]
    t = threading.Thread(target=httpd.serve_forever, daemon=True)
    t.start()
    return httpd, port, srv


def _post(port, path, body, headers):
    req = urllib.request.Request(f"http://127.0.0.1:{port}{path}",
                                  data=json.dumps(body).encode(),
                                  headers=headers, method="POST")
    return urllib.request.urlopen(req, timeout=10)


def _get(port, path, headers=None):
    req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", headers=headers or {}, method="GET")
    return urllib.request.urlopen(req, timeout=10)



def test_get_chat_mid_resolves_stashed_message(owned_server):
    """A message far too large to ever fit in a URL still reaches the pilot
    when stashed and referenced via ?mid=, proving the data-loss bug is fixed."""

    mock_pilot = owned_server._pilot
    mock_pilot.send = MagicMock(side_effect=lambda *_a, **_k: (_ for _ in ()))
    mock_pilot.drain_swarm_results = MagicMock(return_value=[])

    with patch("harness.server._pilot", mock_pilot), \
         patch("harness.server._pilot_preflight", return_value=None):

        httpd, port, srv_inst = _server()
        try:
            headers = {"Content-Type": "application/json", "X-Harness-Token": srv_inst._TOKEN}

            assert srv_inst._runners.get(srv_inst._sessions.active) is mock_pilot

            # A transcript far larger than a URL could ever carry (well past
            # the stdlib http.server request-line limit).
            huge_message = "A" * 200_000

            res = _post(port, "/api/chat/stash", {"message": huge_message}, headers)
            assert res.status == 200
            mid = json.loads(res.read().decode())["id"]

            # The mid is tiny -- this URL is nowhere near any length limit,
            # unlike embedding huge_message directly would be.
            url = f"/api/chat?mid={mid}"
            assert len(url) < 200

            res = _get(port, url, headers)
            while True:
                line = res.readline().decode()
                if not line or '{"kind": "done"}' in line or '{"kind": "error"' in line:
                    break

            mock_pilot.send.assert_called_once()
            sent_msg = mock_pilot.send.call_args[0][0]
            assert sent_msg == huge_message
            receipt, = mock_pilot.input_receipts()
            assert receipt["original_text"] == huge_message
            assert mock_pilot.send.call_args.kwargs["input_id"] == receipt["id"]

            # The stash entry was consumed (popped), not left to leak forever.
            from harness.api import sessions
            assert mid not in sessions._CHAT_STASH
        finally:
            httpd.shutdown()


def test_get_chat_unknown_mid_refuses_without_consuming_input(owned_server):
    """Expired staging refuses admission and leaves existing input intact."""

    mock_pilot = owned_server._pilot
    mock_pilot.send = MagicMock(side_effect=lambda *_a, **_k: (_ for _ in ()))
    mock_pilot.drain_swarm_results = MagicMock(return_value=[])

    with patch("harness.server._pilot", mock_pilot), \
         patch("harness.server._pilot_preflight", return_value=None):

        httpd, port, srv_inst = _server()
        try:
            headers = {"Content-Type": "application/json", "X-Harness-Token": srv_inst._TOKEN}

            assert srv_inst._runners.get(srv_inst._sessions.active) is mock_pilot

            queued = mock_pilot.enqueue_prompt("  keep this draft\n")
            before = mock_pilot.input_receipts()
            with pytest.raises(urllib.error.HTTPError) as error:
                _get(port, "/api/chat?mid=doesnotexist&message=do+not+send", headers)
            assert error.value.code == 409
            payload = json.loads(error.value.read())
            assert payload["code"] == "input_stash_expired"
            assert payload["ok"] is False
            mock_pilot.send.assert_not_called()
            assert mock_pilot.input_receipts() == before
            assert mock_pilot.list_prompts()[0]["id"] == queued["id"]

        finally:
            httpd.shutdown()
