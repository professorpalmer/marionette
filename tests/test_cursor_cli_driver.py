"""Cursor CLI driver: stream-json parse + mocked subprocess (no live agent)."""

from __future__ import annotations

from tests._isolation import isolate_module_attr
import io
import json


from pmharness.drivers.cursor_cli import (
    CursorCliDriver,
    consume_stream_json,
)


def test_consume_partial_deltas_and_skip_flushes():
    lines = [
        json.dumps({
            "type": "system", "subtype": "init",
            "session_id": "s1", "model": "sonnet-4",
        }),
        json.dumps({
            "type": "assistant",
            "message": {"role": "assistant", "content": [{"type": "text", "text": "Hel"}]},
            "timestamp_ms": 1,
        }),
        json.dumps({
            "type": "assistant",
            "message": {"role": "assistant", "content": [{"type": "text", "text": "lo"}]},
            "timestamp_ms": 2,
        }),
        # buffered flush before tool — skip (has model_call_id)
        json.dumps({
            "type": "assistant",
            "message": {"role": "assistant", "content": [{"type": "text", "text": "Hello"}]},
            "timestamp_ms": 3,
            "model_call_id": "mc1",
        }),
        json.dumps({
            "type": "tool_call",
            "subtype": "started",
            "call_id": "c1",
            "tool_call": {"readToolCall": {"args": {"path": "a.py"}}},
        }),
        # final full message without timestamp — skip when we already streamed
        json.dumps({
            "type": "assistant",
            "message": {"role": "assistant", "content": [{"type": "text", "text": "Hello"}]},
        }),
        json.dumps({
            "type": "result",
            "subtype": "success",
            "is_error": False,
            "result": "Hello",
            "session_id": "s1",
            "usage": {"input_tokens": 2, "output_tokens": 1},
        }),
    ]
    deltas = []
    hints = []
    parsed = consume_stream_json(
        lines,
        on_delta=deltas.append,
        on_tool_hint=hints.append,
        expect_partial=True,
    )
    assert deltas == ["Hel", "lo"]
    assert parsed["text"] == "Hello"
    assert len(hints) == 1
    assert hints[0]["name"] == "read_file"
    assert hints[0]["goal"] == "a.py"
    assert hints[0]["id"] == "c1"
    assert hints[0]["status"] == "in_progress"
    assert parsed["tool_calls"][0]["function"]["name"] == "readToolCall"
    assert json.loads(parsed["tool_calls"][0]["function"]["arguments"])["path"] == "a.py"
    assert parsed["session_id"] == "s1"
    assert parsed["error"] is None



def test_consume_tool_hint_unwraps_generic_tool_key():
    lines = [
        json.dumps({
            "type": "tool_call",
            "subtype": "started",
            "call_id": "c9",
            "tool_call": {
                "tool": {"name": "Shell", "args": {"command": "ls"}},
            },
        }),
        json.dumps({
            "type": "tool_call",
            "subtype": "completed",
            "call_id": "c9",
            "tool_call": {
                "tool": {"name": "Shell", "args": {"command": "ls"}},
            },
        }),
    ]
    hints = []
    consume_stream_json(lines, on_tool_hint=hints.append)
    assert hints[0]["name"] == "run_command"
    assert hints[0]["goal"] == "ls"
    assert hints[0]["status"] == "in_progress"
    assert hints[1]["status"] == "completed"
    assert hints[1]["id"] == "c9"



def test_consume_mcp_tool_hint_uses_server_and_tool_name():
    """mcpToolCall must not paint as 'Tool Call MCP: tool'."""
    lines = [
        json.dumps({
            "type": "tool_call",
            "subtype": "started",
            "call_id": "m1",
            "tool_call": {
                "mcpToolCall": {
                    "args": {
                        "serverIdentifier": "user-puppetmaster",
                        "toolName": "puppetmaster_status",
                    },
                },
            },
        }),
        json.dumps({
            "type": "tool_call",
            "subtype": "started",
            "call_id": "m2",
            "tool_call": {
                "mcpToolCall": {
                    "args": {
                        "providerIdentifier": "MCP",
                        "toolName": "tool",
                    },
                },
            },
        }),
    ]
    hints = []
    consume_stream_json(lines, on_tool_hint=hints.append)
    assert hints[0]["name"] == "call_mcp"
    assert hints[0]["goal"] == "user-puppetmaster/puppetmaster_status"
    assert hints[1]["name"] == "call_mcp"
    # Placeholder server/tool names are dropped — empty goal, not "MCP: tool".
    assert "goal" not in hints[1] or not hints[1].get("goal")



def test_consume_stream_json_accumulates_thinking_into_reasoning():
    lines = [
        json.dumps({
            "type": "assistant",
            "message": {
                "role": "assistant",
                "content": [{"type": "text", "text": "Looking up."}],
            },
            "timestamp_ms": 1,
        }),
        json.dumps({"type": "thinking", "text": "Schedules was last. "}),
        json.dumps({
            "type": "thinking",
            "text": "No named section remains queued.",
        }),
        json.dumps({
            "type": "result",
            "is_error": False,
            "result": "Looking up.",
        }),
    ]
    thoughts: list[str] = []
    parsed = consume_stream_json(lines, on_reasoning_delta=thoughts.append)
    assert thoughts == [
        "Schedules was last. ",
        "No named section remains queued.",
    ]
    assert parsed["reasoning"] == (
        "Schedules was last. No named section remains queued."
    )



def test_system_preserves_cache_matrix_fair_protocol_blocks():
    from pmharness.drivers.cursor_cli import _system_for_cursor_agent

    fair = (
        "You are Marionette cache-matrix bench pilot.\n"
        "Stable marker: marionette_cache_matrix_stable_v1\n"
        "\n\n"
        "# Tool manifest (schema only; native loop differs)\n"
        '[{"type":"function","function":{"name":"cache_matrix_noop"}}]\n'
        "\n\n"
        "You are in Marionette Plan mode. Click Autopilot.\n"
    )
    out = _system_for_cursor_agent(fair)
    assert "marionette_cache_matrix_stable_v1" in out
    assert "# Tool manifest (schema only; native loop differs)" in out
    assert "cache_matrix_noop" in out
    assert "Click Autopilot" not in out


def test_driver_drops_cursor_native_tool_calls(monkeypatch, tmp_path):
    """readToolCall/grepToolCall stay internal — not Marionette native tools."""
    fake_bin = tmp_path / "agent.exe"
    fake_bin.write_text("x", encoding="utf-8")
    stream = "\n".join([
        json.dumps({
            "type": "tool_call",
            "subtype": "started",
            "call_id": "c1",
            "tool_call": {"readToolCall": {"args": {"path": "a.py"}}},
        }),
        json.dumps({
            "type": "assistant",
            "message": {"role": "assistant", "content": [{"type": "text", "text": "hi"}]},
            "timestamp_ms": 1,
        }),
        json.dumps({"type": "result", "is_error": False, "result": "hi"}),
        "",
    ])

    class FakeProc:
        returncode = 0
        stdout = io.StringIO(stream)
        stderr = io.StringIO("")

        def wait(self, timeout=None):
            return 0

        def kill(self):
            pass

    isolate_module_attr(monkeypatch, "pmharness.drivers.cursor_cli", "subprocess", Popen=lambda *a, **k: FakeProc(),
    )
    d = CursorCliDriver(name="cursor-cli:m", model="composer-2.5", agent_binary=str(fake_bin))
    resp = d.chat_stream([{"role": "user", "content": "hi"}], on_delta=lambda _d: None)
    assert resp.meta.get("tool_calls") == []
    assert "readToolCall" in (resp.meta.get("cursor_cli_internal_tools") or [])


def test_resolve_agent_exec_prefers_node_index(tmp_path):
    from pmharness.drivers.cursor_cli import resolve_agent_exec

    root = tmp_path / "cursor-agent"
    ver = root / "versions" / "2026.07.09-deadbeef"
    ver.mkdir(parents=True)
    (ver / "node.exe").write_text("", encoding="utf-8")
    (ver / "index.js").write_text("", encoding="utf-8")
    cmd = root / "agent.cmd"
    cmd.write_text("@echo off\n", encoding="utf-8")
    exec_argv = resolve_agent_exec(str(cmd))
    assert exec_argv[0].endswith("node.exe")
    assert exec_argv[1].endswith("index.js")


def test_build_cmd_passes_trust_and_workspace(tmp_path):
    fake_bin = tmp_path / "agent.exe"
    fake_bin.write_text("x", encoding="utf-8")
    ws = tmp_path / "proj"
    ws.mkdir()
    d = CursorCliDriver(
        name="cursor-cli:m",
        model="composer-2.5",
        agent_binary=str(fake_bin),
        cwd=str(ws),
    )
    cmd = d._build_cmd("hi")
    assert "--trust" in cmd
    assert "--approve-mcps" in cmd
    assert "--workspace" in cmd
    assert str(ws.resolve()) in cmd
    assert "--mode" not in cmd
    d.apply_host_mode(plan=True)
    plan_cmd = d._build_cmd("hi")
    assert plan_cmd[plan_cmd.index("--mode") + 1] == "ask"



def test_driver_missing_binary_errors(monkeypatch):
    monkeypatch.setattr(
        "pmharness.drivers.cursor_cli.resolve_agent_binary",
        lambda: None,
    )
    d = CursorCliDriver(name="cursor-cli:auto", model="auto", agent_binary=None)
    resp = d.complete("ping")
    assert resp.error
    assert "not found" in resp.error.lower() or "Install" in resp.error



def _stream_with_session(native_chat_id: str, text: str = "ok") -> str:
    return "\n".join([
        json.dumps({
            "type": "system",
            "subtype": "init",
            "session_id": native_chat_id,
            "model": "composer-2.5",
        }),
        json.dumps({
            "type": "assistant",
            "message": {"role": "assistant", "content": [{"type": "text", "text": text}]},
            "timestamp_ms": 1,
        }),
        json.dumps({
            "type": "result",
            "is_error": False,
            "result": text,
            "session_id": native_chat_id,
            "usage": {"input_tokens": 1, "output_tokens": 1},
        }),
        "",
    ])


def _install_fake_agent(monkeypatch, tmp_path, streams):
    """Patch Popen to return successive FakeProc streams; capture cmd argv."""
    fake_bin = tmp_path / "agent"
    fake_bin.write_text("#!/bin/sh\n", encoding="utf-8")
    captured = {"cmds": []}
    queue = list(streams)

    class FakeProc:
        def __init__(self, stream: str):
            self.returncode = 0
            self.stdout = io.StringIO(stream)
            self.stderr = io.StringIO("")

        def wait(self, timeout=None):
            return 0

        def kill(self):
            pass

    def fake_popen(cmd, **kwargs):
        captured["cmds"].append(list(cmd))
        if not queue:
            raise AssertionError("unexpected extra agent spawn")
        return FakeProc(queue.pop(0))

    isolate_module_attr(monkeypatch, "pmharness.drivers.cursor_cli", "subprocess", Popen=fake_popen)
    driver = CursorCliDriver(
        name="cursor-cli:m",
        model="composer-2.5",
        agent_binary=str(fake_bin),
        cwd=str(tmp_path),
    )
    return driver, captured



def test_session_switch_resets_native_chat_id(monkeypatch, tmp_path):
    d, captured = _install_fake_agent(
        monkeypatch,
        tmp_path,
        [
            _stream_with_session("native-a", "a"),
            _stream_with_session("native-b", "b"),
        ],
    )
    d.chat(
        [{"role": "user", "content": "in-a"}],
        session_id="sess-a",
    )
    assert d._native_chat_id == "native-a"
    resp = d.chat(
        [{"role": "user", "content": "in-b"}],
        session_id="sess-b",
    )
    assert resp.error is None
    # New Marionette session must not resume the prior native chat.
    assert "--resume" not in captured["cmds"][1]
    assert d._native_chat_id == "native-b"
    assert "sess-a" not in captured["cmds"][1]
    assert "sess-b" not in captured["cmds"][1]



def test_resume_failure_fails_clearly_and_clears_native(monkeypatch, tmp_path):
    fake_bin = tmp_path / "agent"
    fake_bin.write_text("#!/bin/sh\n", encoding="utf-8")
    ok_stream = _stream_with_session("native-ok")
    fail_stream = "\n".join([
        json.dumps({
            "type": "result",
            "is_error": True,
            "result": "Failed to resume session: chat not found",
            "session_id": "",
        }),
        "",
    ])
    captured = {"cmds": []}

    class OkProc:
        returncode = 0
        stdout = io.StringIO(ok_stream)
        stderr = io.StringIO("")

        def wait(self, timeout=None):
            return 0

        def kill(self):
            pass

    class FailProc:
        returncode = 1
        stdout = io.StringIO(fail_stream)
        stderr = io.StringIO("chat not found\n")

        def wait(self, timeout=None):
            return 1

        def kill(self):
            pass

    procs = [OkProc(), FailProc()]

    def sequenced_popen(cmd, **kwargs):
        captured["cmds"].append(list(cmd))
        return procs.pop(0)

    isolate_module_attr(monkeypatch, "pmharness.drivers.cursor_cli", "subprocess", Popen=sequenced_popen)
    d = CursorCliDriver(
        name="cursor-cli:m",
        model="composer-2.5",
        agent_binary=str(fake_bin),
        cwd=str(tmp_path),
    )
    d.chat([{"role": "user", "content": "hi"}], session_id="sess-r")
    assert d._native_chat_id == "native-ok"
    resp = d.chat([{"role": "user", "content": "again"}], session_id="sess-r")
    assert resp.error
    assert "failed to resume" in resp.error.lower()
    assert "native-ok" in resp.error
    assert d._native_chat_id is None
    # Must not silently retry a fresh turn without --resume.
    assert len(captured["cmds"]) == 2
    assert "--resume" in captured["cmds"][1]



def _print_stream(model, usage=None):
    return "\n".join([
        json.dumps({
            "type": "system",
            "subtype": "init",
            "session_id": "native-1",
            "model": model,
        }),
        json.dumps({
            "type": "assistant",
            "message": {
                "role": "assistant",
                "content": [{"type": "text", "text": "hi"}],
            },
        }),
        json.dumps({
            "type": "result",
            "is_error": False,
            "result": "hi",
            "session_id": "native-1",
            "usage": usage or {"inputTokens": 12, "outputTokens": 3},
        }),
        "",
    ])


class _PrintProc:
    def __init__(self, stream):
        self.returncode = 0
        self.stdout = io.StringIO(stream)
        self.stderr = io.StringIO("")

    def wait(self, timeout=None):
        return 0

    def kill(self):
        pass



def test_print_path_fails_closed_on_fable_vs_luna(monkeypatch, tmp_path):
    fake_bin = tmp_path / "agent"
    fake_bin.write_text("x", encoding="utf-8")
    isolate_module_attr(monkeypatch, "pmharness.drivers.cursor_cli", "subprocess", Popen=lambda *a, **k: _PrintProc(_print_stream("gpt-5.6-luna-medium")),
    )
    d = CursorCliDriver(
        name="cursor-cli:claude-fable-5-high",
        model="claude-fable-5-high",
        agent_binary=str(fake_bin),
    )
    resp = d.chat([{"role": "user", "content": "hi"}])
    assert resp.error
    assert "gpt-5.6-luna-medium" in resp.error
    assert "claude-fable-5-high" in resp.error
    assert resp.model == "gpt-5.6-luna-medium"
    assert resp.meta["requested_model"] == "claude-fable-5-high"
    assert resp.meta["served_model"] == "gpt-5.6-luna-medium"
    assert resp.meta["identity_status"] == "mismatch"
    assert d._native_chat_id is None
    assert resp.meta.get("finish_reason") not in ("completed", "stop")
    assert resp.meta.get("stream_terminal") != "stop"



def test_driver_timeout_does_not_stamp_natural(monkeypatch, tmp_path):
    import subprocess

    fake_bin = tmp_path / "agent"
    fake_bin.write_text("#!/bin/sh\n", encoding="utf-8")
    stream = "\n".join([
        json.dumps({
            "type": "assistant",
            "message": {"role": "assistant", "content": [{"type": "text", "text": "partial"}]},
            "timestamp_ms": 1,
        }),
        "",
    ])

    class TimeoutProc:
        returncode = None
        stdout = io.StringIO(stream)
        stderr = io.StringIO("")

        def wait(self, timeout=None):
            raise subprocess.TimeoutExpired(cmd="agent", timeout=timeout or 1)

        def kill(self):
            self.returncode = -9

    isolate_module_attr(monkeypatch, "pmharness.drivers.cursor_cli", "subprocess", Popen=lambda *a, **k: TimeoutProc(),
    )
    d = CursorCliDriver(
        name="cursor-cli:m",
        model="composer-2.5",
        agent_binary=str(fake_bin),
        timeout=1,
    )
    resp = d.chat_stream(
        [{"role": "user", "content": "hi"}],
        on_delta=lambda _t: None,
    )
    assert resp.error
    assert "timed out" in resp.error
    assert resp.meta.get("finish_reason") not in ("completed", "stop")
    assert resp.meta.get("stream_terminal") != "stop"
