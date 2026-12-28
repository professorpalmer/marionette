"""TEMPORARY update-skew compat: legacy Electron streaming GET query-token auth.

Pre-v0.9.95 installed Electron main processes send the SSE auth token as
``?token=`` on the streaming GET routes (/api/chat, /api/auto, /api/run). After
an in-app update flipped the backend to header-only auth, those shells 403'd on
every turn ("[aborted] Connection closed before the turn finished"). The
backend now accepts query-token auth ONLY for those exact routes, only on a GET
from a confirmed loopback peer, with the token compared constant-time and never
echoed. Everything else keeps rejecting query tokens.

These tests lock the narrow scope in -- and must be DELETED together with the
shim once pre-v0.9.95 app shells are out of support (see the removal criterion
next to ``legacy_stream_query_token_ok`` in harness/server.py).
"""
import threading
import urllib.error
import urllib.request

import pytest


@pytest.fixture(scope="module")
def served():
    import harness.server as srv
    from http.server import ThreadingHTTPServer
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), srv.Handler)
    port = httpd.server_address[1]
    t = threading.Thread(target=httpd.serve_forever, daemon=True)
    t.start()
    try:
        yield srv, port
    finally:
        httpd.shutdown()
        httpd.server_close()


def _request(port, path, method="GET"):
    req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", method=method)
    return urllib.request.urlopen(req, timeout=10)



# ---- pure gate function -----------------------------------------------------


# ---- end-to-end through the Handler gate ------------------------------------


def test_query_token_still_403s_on_non_stream_get_apis(served):
    srv, port = served
    for path in ("/api/memory", "/api/config", "/api/chat/events"):
        with pytest.raises(urllib.error.HTTPError) as ei:
            _request(port, f"{path}?token={srv._TOKEN}")
        assert ei.value.code == 403, f"{path} must keep rejecting query tokens"
        body = ei.value.read().decode("utf-8", errors="ignore")
        assert srv._TOKEN not in body
