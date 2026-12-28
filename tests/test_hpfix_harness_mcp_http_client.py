"""Regression tests for HttpMcpClient._post and _session_gate_400."""
from __future__ import annotations

import io
import urllib.error

import pytest

from harness.mcp_client import McpError, McpRemoteError
from harness.mcp_http_client import HttpMcpClient, _SessionExpired, _session_gate_400

_PING = {"jsonrpc": "2.0", "id": 1, "method": "ping"}
_SSE_BODY = b'event: message\ndata: {"jsonrpc":"2.0","id":1,"result":{"ok":true}}\n\n'


class _Resp:
    def __init__(self, body: bytes, ctype: str):
        self.headers = {"Content-Type": ctype}
        self._b = io.BytesIO(body)

    def read(self, n=-1):
        return self._b.read(n)

    def readline(self, n=-1):
        return self._b.readline(n)

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class _Opener:
    def __init__(self, body: bytes = b"", ctype: str = "application/json", error=None):
        self.body = body
        self.ctype = ctype
        self.error = error

    def open(self, req, timeout=None):
        if self.error is not None:
            raise self.error
        return _Resp(self.body, self.ctype)


def _client(monkeypatch, opener, session=None):
    monkeypatch.setenv("HARNESS_ALLOW_PRIVATE_URLS", "1")
    client = HttpMcpClient("x", "http://127.0.0.1:1/rpc")
    client._opener = opener
    client._session_id = session
    return client


def _http_error(code: int, body: bytes):
    return urllib.error.HTTPError("http://127.0.0.1:1/rpc", code, "err", {}, io.BytesIO(body))


def test_sse_content_type_is_case_insensitive(monkeypatch):
    client = _client(monkeypatch, _Opener(_SSE_BODY, "Text/Event-Stream"))
    assert client._post(_PING, 1.0)["result"] == {"ok": True}


def test_sse_lower_case_content_type_still_parses(monkeypatch):
    client = _client(monkeypatch, _Opener(_SSE_BODY, "text/event-stream; charset=utf-8"))
    assert client._post(_PING, 1.0)["result"] == {"ok": True}


def test_non_utf8_body_raises_mcp_error(monkeypatch):
    body = b'{"jsonrpc":"2.0","id":1,"result":{"t":"\xff"}}'
    client = _client(monkeypatch, _Opener(body))
    with pytest.raises(McpError, match="non-UTF-8 response"):
        client._post(_PING, 1.0)


def test_utf8_body_still_decodes(monkeypatch):
    body = '{"jsonrpc":"2.0","id":1,"result":{"t":"é"}}'.encode()
    client = _client(monkeypatch, _Opener(body))
    assert client._post(_PING, 1.0)["result"] == {"t": "é"}


def test_session_gate_400_deeply_nested_body_is_false():
    assert _session_gate_400(b"[" * 100000) is False


def test_session_gate_400_still_matches_gate_body():
    body = (b'{"jsonrpc":"2.0","id":null,"error":{"code":-32000,'
            b'"message":"Bad Request: No valid session ID provided"}}')
    assert _session_gate_400(body) is True


def test_http_400_deeply_nested_body_is_plain_remote_error(monkeypatch):
    client = _client(monkeypatch, _Opener(error=_http_error(400, b"[" * 60000)), session="s1")
    with pytest.raises(McpRemoteError) as exc:
        client._post(_PING, 1.0)
    assert not isinstance(exc.value, _SessionExpired)
    assert "HTTP 400" in str(exc.value)
