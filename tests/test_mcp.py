"""MCP client + manager against an in-repo fake stdio server (zero external deps)."""
import json
import subprocess
import sys
import time
from pathlib import Path

import pytest

import harness.mcp_client as mcp_mod
from harness.mcp_client import StdioMcpClient, McpError
from harness.mcp_manager import McpManager
from harness.tool_discovery import mcp_tools_from_list_result

FAKE = str(Path(__file__).parent / "fixtures" / "fake_mcp_server.py")



def test_mixed_tools_list_payload_keeps_only_valid_rows():
    result = {
        "tools": [
            {
                "name": "good",
                "description": "ok",
                "inputSchema": {"type": "object", "properties": {}},
            },
            {
                "name": "missing_type",
                "description": "ok",
                "inputSchema": {"properties": {}},
            },
            {"name": "", "description": "missing name", "inputSchema": {"type": "object"}},
            {"description": "no name key", "inputSchema": {"type": "object"}},
            {"name": "string_params", "inputSchema": {"type": "object", "parameters": "{}"}},
            {"name": "list_props", "inputSchema": {"type": "object", "properties": []}},
            {"name": "text_props", "inputSchema": {"type": "object", "properties": "abc"}},
            {"name": "not_object", "inputSchema": {"type": "string"}},
            {"name": "schema_is_string", "inputSchema": "object"},
            "not-a-dict",
        ]
    }
    tools = mcp_tools_from_list_result("mixed", result)
    assert [t.name for t in tools] == ["good", "missing_type"]
    assert all(t.server == "mixed" for t in tools)



def test_manager_config_roundtrip(tmp_path):
    import os
    import stat
    cfgp = tmp_path / "mcp.json"
    m = McpManager(config_path=str(cfgp))
    assert m.load_config() == {}
    m.save_server("fake", {"command": sys.executable, "args": [FAKE]})
    assert "fake" in m.load_config()

    if os.name == 'posix':
        mode = os.stat(str(cfgp)).st_mode
        assert stat.S_IMODE(mode) == 0o600

    m.remove_server("fake")
    assert "fake" not in m.load_config()



def test_manager_start_all_reports_errors(tmp_path):
    cfgp = tmp_path / "mcp.json"
    m = McpManager(config_path=str(cfgp))
    m.save_server("good", {"command": sys.executable, "args": [FAKE]})
    m.save_server("bad", {"command": "no-such-cmd-xyz"})
    try:
        report = m.start_all()
        assert report["good"] == 2
        assert isinstance(report["bad"], str) and "error" in report["bad"]
    finally:
        m.stop_all()



def test_allowed_tools_filters_discovery_and_blocks_call(tmp_path):
    """Optional allowed_tools: discovery hides others; call rejects off-list."""
    cfgp = tmp_path / "mcp.json"
    m = McpManager(config_path=str(cfgp))
    m.save_server(
        "fake",
        {
            "command": sys.executable,
            "args": [FAKE],
            "allowed_tools": ["echo"],
        },
    )
    try:
        tools = m.start_server("fake")
        assert {t.name for t in tools} == {"echo"}
        st = next(s for s in m.status() if s["name"] == "fake")
        assert st["allowed_tools"] == ["echo"]
        assert st["tools"] == 1
        out = m.call("fake.echo", {"text": "hi"})
        assert "hi" in json.dumps(out)
        with pytest.raises(McpError, match="allowlist"):
            m.call("fake.add", {"a": 1, "b": 2})
    finally:
        m.stop_all()



def test_start_reaps_child_when_handshake_times_out(tmp_path):
    """start() must stop() the process group if initialize never answers."""
    script = tmp_path / "mute_mcp.py"
    script.write_text(
        "import time\ntime.sleep(60)\n",
        encoding="utf-8",
    )
    spawned = []
    real_popen = subprocess.Popen

    def _capture_popen(*args, **kwargs):
        proc = real_popen(*args, **kwargs)
        spawned.append(proc)
        return proc

    orig = mcp_mod.subprocess.Popen
    mcp_mod.subprocess.Popen = _capture_popen
    c = StdioMcpClient(
        name="mute",
        command=sys.executable,
        args=[str(script)],
        startup_timeout=0.4,
    )
    try:
        with pytest.raises(McpError, match="timeout waiting for initialize"):
            c.start()
        assert spawned, "start() never spawned a child"
        child = spawned[0]
        deadline = time.time() + 3
        while child.poll() is None and time.time() < deadline:
            time.sleep(0.05)
        assert child.poll() is not None, "handshake timeout left the MCP child running"
        assert c._proc is None
    finally:
        mcp_mod.subprocess.Popen = orig
        try:
            c.stop()
        except Exception:
            pass
        for proc in spawned:
            if proc.poll() is None:
                proc.kill()


class _McpPilot:
    """Says it'll use a tool, fires one call_mcp, then finishes."""
    name = "mcp-pilot"
    def __init__(self): self.n = 0
    def complete(self, prompt, *, system=None):
        from pmharness.drivers.openai_compat import DriverResponse

        self.n += 1
        if self.n == 1:
            t = '{"say":"calling echo","actions":[{"kind":"call_mcp","tool":"fake.echo","arguments":{"text":"pong"}}]}'
        else:
            t = '{"say":"Done.","actions":[]}'
        return DriverResponse(text=t, tokens_out=10, latency_ms=1.0)


@pytest.mark.swarm  # constructs a ConversationalSession (pilot build)
def test_pilot_calls_mcp_tool(tmp_path):
    """Pilot -> call_mcp -> MCP manager end-to-end (fake stdio server, no network)."""
    from harness.config import HarnessConfig
    from harness.conversation import ConversationalSession

    cfg = HarnessConfig(driver="stub-oracle-v2", state_dir=str(tmp_path))
    s = ConversationalSession(cfg)
    s.pilot = _McpPilot()
    m = McpManager(config_path=str(tmp_path / "mcp.json"))
    m.save_server("fake", {"command": sys.executable, "args": [FAKE]})
    m.start_server("fake")
    s._mcp = m
    try:
        events = list(s.send("use the echo tool"))
        results = [e for e in events if e.kind == "action_result"]
        assert results, "expected an action_result from the mcp call"
        assert results[0].data.get("adapter") == "mcp"
        assert "pong" in results[0].data["artifacts"][0]["headline"]
    finally:
        m.stop_all()
