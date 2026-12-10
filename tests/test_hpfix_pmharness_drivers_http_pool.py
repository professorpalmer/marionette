"""A 3xx answer to a pooled request must not make the pool send the request
again. The redirect is followed from the response already received.
"""
from __future__ import annotations

import http.server
import threading
import urllib.error
import urllib.request

import pytest

from pmharness.drivers import http_pool


@pytest.fixture
def server():
    calls = []

    class Handler(http.server.BaseHTTPRequestHandler):
        status = 307

        def log_message(self, *_a):
            return

        def _answer(self):
            calls.append((self.command, self.path))
            if self.path == "/start":
                self.send_response(type(self).status)
                self.send_header("Location", "/done")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            body = b"done"
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self):
            self.rfile.read(int(self.headers.get("Content-Length", 0)))
            self._answer()

        def do_GET(self):
            self._answer()

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        yield Handler, srv.server_address[1], calls
    finally:
        srv.shutdown()
        srv.server_close()
        http_pool.reset()


def _request(port, method, data=None):
    return urllib.request.Request("http://127.0.0.1:%d/start" % port, data=data, method=method)


def test_post_307_is_sent_once_and_raises(server):
    handler, port, calls = server
    handler.status = 307
    with pytest.raises(urllib.error.HTTPError) as err:
        http_pool.urlopen(_request(port, "POST", b"{}"), timeout=5)
    assert err.value.code == 307
    assert calls == [("POST", "/start")]


def test_post_302_is_sent_once_then_followed(server):
    handler, port, calls = server
    handler.status = 302
    with http_pool.urlopen(_request(port, "POST", b"{}"), timeout=5) as resp:
        assert resp.read() == b"done"
    assert calls == [("POST", "/start"), ("GET", "/done")]


def test_get_307_still_follows(server):
    handler, port, calls = server
    handler.status = 307
    with http_pool.urlopen(_request(port, "GET"), timeout=5) as resp:
        assert resp.read() == b"done"
    assert calls == [("GET", "/start"), ("GET", "/done")]


def test_304_raises_without_resend(server):
    handler, port, calls = server
    handler.status = 304
    with pytest.raises(urllib.error.HTTPError) as err:
        http_pool.urlopen(_request(port, "GET"), timeout=5)
    assert err.value.code == 304
    assert calls == [("GET", "/start")]


def test_post_200_is_unchanged(server):
    _handler, port, calls = server
    req = urllib.request.Request("http://127.0.0.1:%d/done" % port, data=b"{}", method="POST")
    with http_pool.urlopen(req, timeout=5) as resp:
        assert resp.status == 200
        assert resp.read() == b"done"
    assert calls == [("POST", "/done")]
