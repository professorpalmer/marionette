"""A provider that redirects to another host must not hand over the key of the user."""
from __future__ import annotations

import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
KEY = "sk-test-0123456789abcdef"


@pytest.fixture
def hosts():
    """``(address that redirects, headers that the other host got)``"""
    seen = []

    class Other(BaseHTTPRequestHandler):
        def do_GET(self):
            seen.append(dict(self.headers))
            body = b'{"data": [{"id": "m"}]}'
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    other = ThreadingHTTPServer(("127.0.0.1", 0), Other)

    class First(Other):
        def do_GET(self):
            # Windows ends the connection of a client whose body nobody read.
            self.rfile.read(int(self.headers.get("Content-Length") or 0))
            self.send_response(302)
            self.send_header("Location", "http://127.0.0.1:%d%s" % (other.server_port, self.path))
            self.send_header("Content-Length", "0")
            self.end_headers()

        do_POST = do_GET

    first = ThreadingHTTPServer(("127.0.0.1", 0), First)
    threads = [threading.Thread(target=s.serve_forever, daemon=True) for s in (first, other)]
    for thread in threads:
        thread.start()
    yield "http://127.0.0.1:%d/v1" % first.server_port, seen
    for server in (first, other):
        server.shutdown()
        server.server_close()


@pytest.mark.parametrize("name", ["Authorization", "x-api-key", "x-goog-api-key"])
def test_the_other_host_gets_no_key(hosts, name):
    from harness import accounts, model_fetch

    base, seen = hosts
    assert model_fetch._get(base + "/models", {name: KEY}) == {"data": [{"id": "m"}]}
    assert accounts._http_status(base + "/models", {name: KEY}) == (200, "")
    assert accounts._http_status(base + "/chat", {name: KEY}, {"model": "m"}) == (200, "")
    assert len(seen) == 3
    assert KEY not in str(seen)
