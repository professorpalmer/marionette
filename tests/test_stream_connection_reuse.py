"""A streamed turn gives its connection back to the keep-alive pool.

The driver stops reading at ``[DONE]``. The blank line and the terminal
chunk stay unread, so before the pool read the short tail at close, each
streamed step opened a new TCP and TLS connection.
"""
from __future__ import annotations

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from pmharness.drivers import http_pool
from pmharness.drivers.openai_compat import OpenAICompatDriver


class _Sse(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    connections: set = set()
    late = False

    def log_message(self, *a):
        pass

    def do_POST(self):
        _Sse.connections.add(self.client_address)
        self.rfile.read(int(self.headers.get("Content-Length") or 0))
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Transfer-Encoding", "chunked")
        self.end_headers()

        def chunk(payload: bytes) -> None:
            self.wfile.write(b"%x\r\n%s\r\n" % (len(payload), payload))
            self.wfile.flush()

        delta = {"choices": [{"index": 0, "delta": {"content": "hi"}}]}
        done = {"choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 3, "completion_tokens": 1}}
        chunk(b"data: " + json.dumps(delta).encode() + b"\n\n")
        chunk(b"data: " + json.dumps(done).encode() + b"\n\n")
        chunk(b"data: [DONE]\n\n")
        if _Sse.late:
            time.sleep(0.02)
        self.wfile.write(b"0\r\n\r\n")
        self.wfile.flush()


@pytest.fixture
def base_url():
    http_pool.reset()
    _Sse.connections = set()
    srv = ThreadingHTTPServer(("127.0.0.1", 0), _Sse)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_address[1]}/v1"
    srv.shutdown()
    srv.server_close()
    http_pool.reset()


@pytest.mark.parametrize("late", [False, True])
def test_streamed_turns_share_one_connection(base_url, monkeypatch, late):
    monkeypatch.setattr(_Sse, "late", late)
    # The time bound has its own test; a loaded runner can hold the tail longer.
    monkeypatch.setattr(http_pool, "_TAIL_SECONDS", 2.0)
    driver = OpenAICompatDriver("local:e/m", "m", base_url, "LOCAL_E_API_KEY", allow_keyless=True)
    for _ in range(3):
        result = driver.chat_stream([{"role": "user", "content": "x"}], on_delta=lambda s: None)
        assert result.text == "hi"
    assert len(_Sse.connections) == 1
