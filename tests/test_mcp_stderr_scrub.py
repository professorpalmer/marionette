from __future__ import annotations

import sys

import pytest

from harness.mcp_client import McpError, StdioMcpClient

# A server that prints its own secrets on stderr, then dies before it answers.
_DYING_SERVER = r"""
import os, sys, time
sys.stderr.write("auth failed for %s\n" % os.environ["MY_SERVICE_TOKEN"])
sys.stderr.write("retry with ghp_abcdefghijklmnopqrstuvwxyz0123456789\n")
sys.stderr.flush()
time.sleep(0.3)
sys.exit(3)
"""


def test_the_stderr_tail_of_a_dead_server_has_no_secrets():
    # Idea from OpenCode (MIT): the tail reaches the pilot and the provider.
    client = StdioMcpClient(
        "leaky", sys.executable, ["-c", _DYING_SERVER],
        env={"MY_SERVICE_TOKEN": "zq9-plain-value-777"}, startup_timeout=10.0)
    try:
        with pytest.raises(McpError) as caught:
            client.start()
    finally:
        client.stop()
    text = str(caught.value)
    assert "auth failed for REDACTED" in text
    assert "zq9-plain-value-777" not in text and "ghp_abcdef" not in text
