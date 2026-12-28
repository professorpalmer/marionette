"""Claude workers run on the plan sign-in of the Claude Code program."""

import json
from types import SimpleNamespace

import pytest

from harness import swarm_model_pin as pins
from harness.edit_engines import _summarize_agentic_result, run_edit_worker


@pytest.fixture
def claude(monkeypatch):
    """Claude Code is there, and Anthropic gives the app no worker key."""
    monkeypatch.setattr("harness.swarm_worker_allowlist.native_claude_available", lambda: True)
    monkeypatch.setattr("harness.auto_registry.keyed_agentic_providers", lambda: {"opencode-go"})
    monkeypatch.setattr("harness.marionette_registry.ensure_claude_worker_row", lambda model: True)
    monkeypatch.setattr("pmharness.drivers.claude_cli.resolve_claude_binary", lambda: "/x/claude")


@pytest.mark.parametrize("pin", [
    "claude-code/claude-opus-5-6", "claude-code/opus-5-6", "claude-code:claude-opus-5-6",
    "agentic/claude-opus-5-6", "claude-opus-5-6", "anthropic:claude-opus-5-6",
    "anthropic/claude-opus-5-6", "claude-code/anthropic/claude-opus-5-6",
])
def test_a_claude_pin_runs_through_claude_code(claude, pin):
    resolved, error = pins.resolve_worker_model_pin(pin, "low")
    assert not error
    assert (resolved.adapter, resolved.model, resolved.requested) == ("claude-code", "claude-opus-5-6", pin)
    fields = resolved.payload_fields()
    assert fields["billing"] == "plan" and fields["executable"] == ["/x/claude"]
    assert fields["allowed_adapters"] == ["claude-code"] and fields["auto_route"] is False
    assert "provider" not in fields
    assert pins.agentic_pin_matches_routed_model(resolved, "claude-code/claude-opus-5-6")
    assert not pins.agentic_pin_matches_routed_model(resolved, "claude-sonnet-5-6")


@pytest.mark.parametrize("pin", [
    "bedrock:claude-sonnet-4", "openrouter:anthropic/claude-opus-5.6", "gpt-6-astra", "", "codex/gpt-6-astra",
])
def test_each_other_pin_keeps_its_route(claude, pin):
    assert pins.native_cli_for_pin(pin)[0] == ("codex" if pin.startswith("codex/") else "")


def test_an_anthropic_worker_key_wins_over_the_plan(claude, monkeypatch):
    monkeypatch.setattr("harness.auto_registry.keyed_agentic_providers", lambda: {"anthropic"})
    assert pins.native_cli_for_pin("claude-opus-5-6") == ("", "")
    assert pins.native_cli_for_pin("claude-code/claude-opus-5-6") == ("claude-code", "claude-opus-5-6")


def test_a_named_program_that_is_not_there_fails_closed(claude, monkeypatch):
    monkeypatch.setattr("harness.swarm_worker_allowlist.native_claude_available", lambda: False)
    out = pins.resolve_swarm_model_pin("claude-code/claude-opus-5-6")
    assert out["demoted"] and out["auto_route"] is False and not out["pin_fields"]
    assert "Worker platforms" in out["reason"]
    out = pins.resolve_swarm_model_pin("claude-code/claude-opus-5-6", allowed_adapters=["agentic"])
    assert out["demoted"]


@pytest.mark.parametrize("lock,status,available", [
    (True, {"installed": True, "authenticated": True}, True),
    (False, {"installed": True, "authenticated": True}, False),
    (True, {"installed": False, "authenticated": True}, False),
    (True, {"installed": True, "authenticated": False}, False),
])
def test_what_makes_claude_code_available(monkeypatch, lock, status, available):
    from harness.swarm_worker_allowlist import native_claude_available
    monkeypatch.setattr("puppetmaster.platform_lock.is_adapter_enabled", lambda adapter: lock)
    monkeypatch.setattr("harness.claude_cli_auth.get_status", lambda: status)
    assert native_claude_available() is available


@pytest.mark.parametrize("model,adapter,fails", [
    ("claude-code/claude-opus-5-6", "", False), ("claude-code/claude-opus-5-6", "claude-code", False),
    ("claude-code/claude-opus-5-6", "agentic", True), ("claude-code/claude-opus-5-6", "codex", True),
    ("agentic/claude-opus-5-6", "agentic", False), ("claude-opus-5-6", "claude-code", False),
    ("", "claude-code", True), ("agentic/claude-opus-5-6", "claude-code", False),
    ("anthropic/claude-opus-5-6", "claude-code", False), ("opus-5-6", "claude-code", False),
    ("gpt-6-astra", "claude-code", True),
])
def test_the_adapter_beside_the_pin(claude, model, adapter, fails):
    from harness.send_loop_dispatch import _strict_agentic_dispatch
    pin, strict, error = _strict_agentic_dispatch(SimpleNamespace(model=model, adapter=adapter, reasoning_effort="low"))
    assert strict and bool(error) is fails
    assert fails or (pin.adapter == "claude-code" and pin.reasoning_effort == "low")


@pytest.mark.parametrize("expects_diff,mode", [(True, "acceptEdits"), (False, "plan")])
def test_the_worker_payload(claude, monkeypatch, expects_diff, mode):
    from test_edit_engines import _cfg, _install_agentic_mocks
    specs = []
    _install_agentic_mocks(monkeypatch, capture_specs=specs)
    monkeypatch.setattr("harness.edit_engines.agentic_available", lambda: False)
    pin, _ = pins.resolve_worker_model_pin("claude-opus-5-6")
    run_edit_worker(_cfg("/unused"), "Inspect code", agentic_pin=pin, expects_diff=expects_diff,
                    reasoning_effort="none")
    payload = specs[0]["payload"]
    assert specs[0]["adapter"] == "claude-code"
    assert payload["permission_mode"] == mode and payload["billing"] == "plan"
    assert payload["extra_args"] == ["--effort", "low"] and payload["timeout_seconds"] == 900
    # The program reads the prompt first, so a read-only worker has none: its whole instruction counts.
    assert ("prompt" in payload) is expects_diff
    assert ("FINDING/RISK/DECISION" in specs[0]["instruction"]) is not expects_diff
    assert "submit_findings" not in specs[0]["instruction"]


def test_a_swarm_role_reaches_the_program(claude, monkeypatch, tmp_path):
    from pmharness import bridge
    from pmharness.intent import DriverIntent
    from test_bridge_agentic_swarm_routing import _CapturingWorkerSpec, _FakeOrchestrator
    monkeypatch.setattr("puppetmaster.workers.WorkerSpec", _CapturingWorkerSpec)
    monkeypatch.setattr("puppetmaster.orchestrator.Orchestrator", _FakeOrchestrator)
    monkeypatch.setattr(bridge, "_warn_if_unindexed", lambda *_, **_k: None)
    _CapturingWorkerSpec._last_captured = []
    result = bridge.execute_intent(DriverIntent(
        action="run_swarm", goal="Inspect routing", roles=["explore", "security-review"],
        model="agentic/claude-opus-5-6",
    ), cwd=str(tmp_path), state_dir=str(tmp_path / "state"))
    assert result.adapter == "claude-code"
    first, second = _CapturingWorkerSpec._last_captured
    assert first.payload["permission_mode"] == second.payload["permission_mode"] == "plan"
    assert "prompt" not in first.payload and "prompt" not in second.payload
    assert first.instruction != second.instruction and "Inspect routing" in first.instruction


def test_a_failed_program_reports_no_finding(claude, monkeypatch):
    from test_edit_engines import _cfg, _install_agentic_mocks
    text = "API Error: 401 the sign-in of this program is not valid. " * 6
    failed = SimpleNamespace(type="verification", payload={
        "failure": "not_authenticated", "last_message": text, "stdout": '{"type":"system"}'})
    result = SimpleNamespace(job=SimpleNamespace(id="j"), artifacts=[failed])
    _install_agentic_mocks(monkeypatch, orchestrator_result=result)
    monkeypatch.setattr("harness.edit_engines.finalize_worktree_patch", lambda path, base: ("", []))
    pin, _ = pins.resolve_worker_model_pin("claude-opus-5-6")
    out = run_edit_worker(_cfg("/unused"), "Inspect", agentic_pin=pin, expects_diff=False)
    assert not out.ok and not out.findings


def test_an_event_stream_is_no_message():
    stream = SimpleNamespace(payload={"stdout": '{"type":"system"}', "last_message": ""})
    assert _summarize_agentic_result(SimpleNamespace(artifacts=[stream]))[3] == ""


def test_a_missing_model_row_comes_from_the_starter_list(monkeypatch, tmp_path):
    from harness.marionette_registry import ensure_claude_worker_row
    path = tmp_path / "models.json"
    monkeypatch.setenv("PUPPETMASTER_MODELS_PATH", str(path))
    path.write_text(json.dumps({"version": 1, "models": [{"id": "keep", "adapter": "agentic"}]}), encoding="utf-8")
    assert ensure_claude_worker_row("claude-opus-9-1") and ensure_claude_worker_row("claude-opus-9-1")
    for name in ("claude-unknown-1", "claude", "claude-opus", "gpt-6"):
        assert not ensure_claude_worker_row(name)
    rows = json.loads(path.read_text(encoding="utf-8"))["models"]
    # Before the agentic rows, as a later sync writes it: a new order is a new digest for Puppetmaster.
    assert [row["id"] for row in rows] == ["claude-code/claude-opus-9-1", "keep"]
    assert rows[0]["adapter_model_name"] == "claude-opus-9-1"


@pytest.mark.parametrize("pin,provider,model", [
    ("openrouter/deepseek/deepseek-r1:free", "openrouter", "deepseek/deepseek-r1:free"),
    ("openrouter:deepseek/deepseek-r1:free", "openrouter", "deepseek/deepseek-r1:free"),
    ("deepseek/deepseek-r1:free", "", "deepseek/deepseek-r1:free"),
    ("agentic/opencode-go/kimi:thinking", "opencode-go", "kimi:thinking"),
    ("codex-plan/gpt-5", "openai-codex", "gpt-5"), ("codex-plan:gpt-5", "openai-codex", "gpt-5"),
])
def test_a_model_name_can_hold_a_colon(pin, provider, model):
    assert pins._parse_pin_provider_model(pin) == (provider, model)


@pytest.mark.parametrize("pin,expected", [
    ("openrouter:openai/gpt-5.6-luna-pro", "openrouter:openai/gpt-5.6-luna"),
    ("agentic/openai-codex/gpt-5.6-luna-pro", "agentic/openai-codex/gpt-5.6-luna"),
    ("gpt-5.6-luna-pro", "gpt-5.6-luna"),
    ("openrouter/openai/gpt-5.6-luna-max", "openrouter:openai/gpt-5.6-luna"),
    ("openai-codex/gpt-5.6-luna-max", "openai-codex:gpt-5.6-luna"),
    ("agentic/luna max", "agentic/gpt-5.6-luna"), ("luna max", "gpt-5.6-luna"),
])
def test_a_changed_model_name_keeps_its_provider_and_vendor(pin, expected):
    assert pins.normalize_swarm_model_pin_request(pin)[0] == expected


def test_a_swarm_that_cannot_start_leaves_no_listener(monkeypatch, tmp_path):
    from pmharness import bridge
    from pmharness.intent import DriverIntent
    installed = []
    monkeypatch.setattr(bridge, "_install_delta_sink", lambda sink: installed.append(sink) or (lambda: installed.clear()))
    (tmp_path / "file").write_text("x", encoding="utf-8")
    with pytest.raises(Exception):
        bridge.execute_intent(DriverIntent(action="run_swarm", goal="g"), cwd=str(tmp_path),
                              state_dir=str(tmp_path / "file" / "state"), on_delta=print)
    assert not installed


@pytest.mark.parametrize("pin,found", [
    ("meta/llama-3:free", "a"), ("openrouter/meta/llama-3:free", "a"), ("openrouter:meta/llama-3:free", "a"),
    ("agentic/openrouter/meta/llama-3:free", "a"), ("groq/llama-3:free", "b"), ("groq:llama-3:free", "b"),
    ("groq/meta/llama-3:free", None), ("llama-3", None), ("qwen3:8b", "c"), ("agentic/qwen3:8b", "c"),
    ("openrouter/deepseek-v4.1-flash", None), ("opencode-go/deepseek-v4.1-flash", "e"),
])
def test_a_registry_pin_with_a_colon_in_the_model(pin, found):
    rows = [
        {"id": "a", "adapter_model_name": "meta/llama-3:free", "payload_defaults": {"provider": "openrouter"}},
        {"id": "b", "adapter_model_name": "llama-3:free", "payload_defaults": {"provider": "groq"}},
        {"id": "c", "adapter_model_name": "qwen3:8b", "payload_defaults": {"provider": "ollama"}},
        {"id": "d", "adapter_model_name": "deepseek-v4-flash", "payload_defaults": {"provider": "openrouter"}},
        {"id": "e", "adapter_model_name": "deepseek-v4-flash", "payload_defaults": {"provider": "opencode-go"}},
    ]
    match = pins._exact_registry_pin(pin, rows)
    assert (match or {}).get("pinned_model") == found


def test_the_program_path_does_not_depend_on_the_folder(monkeypatch, tmp_path):
    import os
    from pmharness.drivers.claude_cli import resolve_claude_binary
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("shutil.which", lambda name: name)
    for command in ("./mycl", ""):
        monkeypatch.setenv("CLAUDE_CODE_COMMAND", command)
        assert os.path.isabs(resolve_claude_binary())


def test_an_mcp_tool_with_null_properties_gets_an_empty_object():
    from harness.pilot import build_tools_schema
    tool = SimpleNamespace(server="s", name="t", description="d", input_schema={"properties": None})
    schema = [item for item in build_tools_schema([tool]) if item["function"]["name"] == "s__t"
              or item["function"]["name"].endswith("t") and "s__" in item["function"]["name"]]
    assert schema and schema[0]["function"]["parameters"] == {"type": "object", "properties": {}}
