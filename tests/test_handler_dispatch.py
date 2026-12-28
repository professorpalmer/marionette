"""Characterization: table-driven Handler GET/POST dispatch + auth.

Locks status codes and auth behavior for a sample of guarded routes
after compressing do_GET / _handle_post_json into path→handler maps.
"""
from __future__ import annotations

import json
import threading
import urllib.error
import urllib.request

import pytest


def _serve():
    import harness.server as srv

    # Rebuild tables if a prior test imported server before this module's patches.
    srv._POST_JSON_ROUTES = None
    srv._GET_ROUTES = None
    from http.server import ThreadingHTTPServer

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), srv.Handler)
    port = httpd.server_address[1]
    t = threading.Thread(target=httpd.serve_forever, daemon=True)
    t.start()
    return srv, httpd, port



def _post(port, path, body=None, token=None):
    headers = {"Content-Type": "application/json"}
    if token:
        headers["X-Harness-Token"] = token
    data = json.dumps(body or {}).encode()
    req = urllib.request.Request(
        f"http://127.0.0.1:{port}{path}",
        data=data,
        headers=headers,
        method="POST",
    )
    return urllib.request.urlopen(req, timeout=10)



def test_post_rejects_missing_token():
    srv, httpd, port = _serve()
    try:
        with pytest.raises(urllib.error.HTTPError) as ei:
            _post(port, "/api/settings", body={})
        assert ei.value.code == 403
    finally:
        httpd.shutdown()
        httpd.server_close()
