"""urllib copies every request header to a redirect target. A provider, relay
or local endpoint that answered 3xx to another host got the API key there.
"""
from __future__ import annotations

import http.server
import threading
import urllib.request

import pytest

from pmharness.drivers import http_pool

_CREDENTIALS = {"authorization": "Bearer sk-test", "x-api-key": "sk-test-2", "x-goog-api-key": "sk-test-3"}


@pytest.fixture
def servers():
    seen = {}

    class Target(http.server.BaseHTTPRequestHandler):
        def log_message(self, *_a):
            return

        def do_GET(self):
            seen["headers"] = {k.lower(): v for k, v in self.headers.items()}
            body = b'{"ok": true}'
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    target = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Target)

    class Origin(http.server.BaseHTTPRequestHandler):
        location = ""

        def log_message(self, *_a):
            return

        def do_POST(self):
            self.rfile.read(int(self.headers.get("Content-Length", 0)))
            if self.path == "/v1/chat":
                self.send_response(302)
                self.send_header("Location", type(self).location)
                self.send_header("Content-Length", "0")
                self.end_headers()

        def do_GET(self):
            Target.do_GET(self)

    origin = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Origin)
    for srv in (target, origin):
        threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        yield Origin, origin.server_address[1], target.server_address[1], seen
    finally:
        for srv in (target, origin):
            srv.shutdown()
            srv.server_close()
        http_pool.reset()


def _post(port):
    req = urllib.request.Request(
        "http://127.0.0.1:%d/v1/chat" % port, data=b"{}", method="POST",
        headers=dict(_CREDENTIALS, **{"Content-Type": "application/json", "Accept": "application/json"}),
    )
    with http_pool.urlopen(req, timeout=5) as resp:
        resp.read()


def test_cross_origin_redirect_sends_no_credentials(servers):
    origin_cls, origin_port, target_port, seen = servers
    origin_cls.location = "http://127.0.0.1:%d/elsewhere" % target_port
    _post(origin_port)
    assert not set(_CREDENTIALS) & set(seen["headers"])
    assert seen["headers"]["accept"] == "application/json"


def test_same_origin_redirect_keeps_credentials(servers):
    origin_cls, origin_port, _target_port, seen = servers
    origin_cls.location = "http://127.0.0.1:%d/moved" % origin_port
    _post(origin_port)
    assert seen["headers"]["authorization"] == "Bearer sk-test"
    assert seen["headers"]["x-api-key"] == "sk-test-2"
