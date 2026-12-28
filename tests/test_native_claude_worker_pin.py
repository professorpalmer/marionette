"""Claude workers run on the plan sign-in of the Claude Code program."""

import json
from types import SimpleNamespace

import pytest

from harness import swarm_model_pin as pins
from harness.edit_engines import run_edit_worker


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



def test_an_anthropic_worker_key_wins_over_the_plan(claude, monkeypatch):
    monkeypatch.setattr("harness.auto_registry.keyed_agentic_providers", lambda: {"anthropic"})
    assert pins.native_cli_for_pin("claude-opus-5-6") == ("", "")
    assert pins.native_cli_for_pin("claude-code/claude-opus-5-6") == ("claude-code", "claude-opus-5-6")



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
