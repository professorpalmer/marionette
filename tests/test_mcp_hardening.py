"""Security/robustness hardening for MCP clients (malicious / buggy servers)."""
from __future__ import annotations

from pathlib import Path


from harness.mcp_http_client import HttpMcpClient, SafeRedirectHandler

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
