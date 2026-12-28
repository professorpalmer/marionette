"""Regression tests for HttpMcpClient._post and _session_gate_400."""
from __future__ import annotations



from harness.mcp_http_client import _session_gate_400

_PING = {"jsonrpc": "2.0", "id": 1, "method": "ping"}
_SSE_BODY = b'event: message\ndata: {"jsonrpc":"2.0","id":1,"result":{"ok":true}}\n\n'



def test_session_gate_400_still_matches_gate_body():
    body = (b'{"jsonrpc":"2.0","id":null,"error":{"code":-32000,'
            b'"message":"Bad Request: No valid session ID provided"}}')
    assert _session_gate_400(body) is True
