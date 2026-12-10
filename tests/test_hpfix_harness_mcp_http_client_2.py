"""Regression tests for HttpMcpClient._post on cut-short and non-object bodies."""
from __future__ import annotations

import http.client
import io
import json

import pytest

from harness.mcp_client import McpError
from harness.mcp_http_client import HttpMcpClient

_PING = {"jsonrpc": "2.0", "id": 1, "method": "ping"}


class _Resp:
    def __init__(self, body: bytes, error=None):
        self.headers = {"Content-Type": "application/json"}
        self._b = io.BytesIO(body)
        self._error = error

    def read(self, n=-1):
        if self._error is not None:
            raise self._error
        return self._b.read(n)

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class _Opener:
    def __init__(self, body: bytes = b"", error=None):
        self.body = body
        self.error = error

    def open(self, req, timeout=None):
        return _Resp(self.body, self.error)


def _client(monkeypatch, opener):
    monkeypatch.setenv("HARNESS_ALLOW_PRIVATE_URLS", "1")
    client = HttpMcpClient("x", "http://127.0.0.1:1/rpc")
    client._opener = opener
    client._initialized = True
    return client


def test_incomplete_read_raises_mcp_error_and_clears_liveness(monkeypatch):
    client = _client(monkeypatch, _Opener(error=http.client.IncompleteRead(b"{", 10)))
    with pytest.raises(McpError, match="unreachable"):
        client._post(_PING, 1.0)
    assert client.alive is False


def test_incomplete_read_in_call_tool_is_mcp_error(monkeypatch):
    client = _client(monkeypatch, _Opener(error=http.client.IncompleteRead(b"{", 10)))
    with pytest.raises(McpError):
        client.call_tool("t", {})


def test_complete_body_keeps_liveness(monkeypatch):
    body = json.dumps({"jsonrpc": "2.0", "id": 1, "result": {"ok": True}}).encode()
    client = _client(monkeypatch, _Opener(body))
    assert client._post(_PING, 1.0)["result"] == {"ok": True}
    assert client.alive is True


def test_json_array_body_raises_mcp_error(monkeypatch):
    body = json.dumps([{"jsonrpc": "2.0", "id": 1, "result": {}}]).encode()
    client = _client(monkeypatch, _Opener(body))
    with pytest.raises(McpError, match="not an object"):
        client._post(_PING, 1.0)


def test_json_array_body_in_call_tool_is_mcp_error(monkeypatch):
    body = json.dumps([{"jsonrpc": "2.0", "id": 1, "result": {}}]).encode()
    client = _client(monkeypatch, _Opener(body))
    with pytest.raises(McpError):
        client.call_tool("t", {})


def test_json_object_body_is_returned(monkeypatch):
    msg = {"jsonrpc": "2.0", "id": 1, "result": {"content": []}}
    client = _client(monkeypatch, _Opener(json.dumps(msg).encode()))
    assert client._post(_PING, 1.0) == msg
    assert client.call_tool("t", {}) == {"content": []}


def test_empty_body_still_returns_none(monkeypatch):
    client = _client(monkeypatch, _Opener(b"  "))
    assert client._post(_PING, 1.0) is None
