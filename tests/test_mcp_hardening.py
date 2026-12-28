"""Security/robustness hardening for MCP clients (malicious / buggy servers)."""
from __future__ import annotations

from pathlib import Path


from harness.mcp_http_client import HttpMcpClient, SafeRedirectHandler
import pytest
from harness.mcp_client import MCP_MAX_RESPONSE_BYTES, McpError, StdioMcpClient

FAKE = str(Path(__file__).parent / "fixtures" / "fake_mcp_server.py")
FAKE_SLOW = str(Path(__file__).parent / "fixtures" / "fake_mcp_server_slow.py")


# -- P3a: response size caps -------------------------------------------------



# -- P3b: stdio lock not held across blocking read ---------------------------



# -- P3c: unresolvable hostname fail-closed ----------------------------------



def test_unresolvable_hostname_allowed_when_private_allowed(monkeypatch):
    """Private/loopback MCP hatch keeps DNS-miss path (no pinned IP)."""
    monkeypatch.setenv("HARNESS_ALLOW_PRIVATE_URLS", "1")

    def boom(host, port, *a, **kw):
        raise OSError("name resolution failed")

    monkeypatch.setattr("harness.url_safety.socket.getaddrinfo", boom)
    client = HttpMcpClient("t", "http://does-not-resolve.invalid/rpc")
    assert client._pinned_ip is None
    handler_types = [type(h) for h in client._opener.handlers]
    assert SafeRedirectHandler in handler_types


def test_unresolvable_hostname_blocked_when_private_disallowed(monkeypatch):
    monkeypatch.delenv("HARNESS_ALLOW_PRIVATE_URLS", raising=False)
    monkeypatch.setenv("PMHARNESS_MCP_ALLOW_PRIVATE", "0")

    def boom(host, port, *a, **kw):
        raise OSError("name resolution failed")

    monkeypatch.setattr("harness.url_safety.socket.getaddrinfo", boom)
    with pytest.raises(McpError) as exc:
        HttpMcpClient("t", "http://does-not-resolve.invalid/rpc")
    msg = str(exc.value).lower()
    assert "could not be resolved" in msg or "unsafe" in msg
