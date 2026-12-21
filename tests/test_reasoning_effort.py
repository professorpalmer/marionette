"""Reasoning effort normalization and Codex API mapping."""

from __future__ import annotations

import json

import pytest

from harness.reasoning_effort import (
    DEFAULT_CODEX_REASONING_EFFORT,
    SWARM_REASONING_EFFORT_ENV,
    anthropic_thinking_budget,
    apply_anthropic_thinking,
    codex_api_effort,
    current_reasoning_effort,
    is_reasoning_mandatory_error,
    model_supports_anthropic_thinking,
    normalize_reasoning_effort,
    worker_effort_setting,
)


@pytest.mark.parametrize("raw,expected", [
    ("low", "low"),
    ("Medium", "medium"),
    ("EXTRA HIGH", "xhigh"),
    ("extra_high", "xhigh"),
    ("ultra", "xhigh"),
    ("ULtra", "xhigh"),
    ("none", "none"),
    ("off", "none"),
    ("", DEFAULT_CODEX_REASONING_EFFORT),
    (None, DEFAULT_CODEX_REASONING_EFFORT),
    ("not-a-level", DEFAULT_CODEX_REASONING_EFFORT),
])
def test_normalize_reasoning_effort(raw, expected):
    assert normalize_reasoning_effort(raw) == expected


def test_codex_api_effort_none_omits():
    assert codex_api_effort("none") is None


@pytest.mark.parametrize("level", ["low", "medium", "high", "xhigh", "max"])
def test_codex_api_effort_maps_levels(level):
    assert codex_api_effort(level) == level


def test_current_reasoning_effort_reads_env(monkeypatch):
    monkeypatch.delenv("HARNESS_CODEX_REASONING_EFFORT", raising=False)
    assert current_reasoning_effort() == DEFAULT_CODEX_REASONING_EFFORT
    monkeypatch.setenv("HARNESS_CODEX_REASONING_EFFORT", "high")
    assert current_reasoning_effort() == "high"


@pytest.mark.parametrize(("stored", "expected"), [
    (None, ""), ("", ""), ("auto", ""), ("ludicrous", ""), ("low", "low"), ("xhigh", "xhigh"),
])
def test_worker_effort_setting_is_empty_on_auto(monkeypatch, stored, expected):
    monkeypatch.delenv(SWARM_REASONING_EFFORT_ENV, raising=False)
    if stored is not None:
        monkeypatch.setenv(SWARM_REASONING_EFFORT_ENV, stored)
    assert worker_effort_setting() == expected


@pytest.mark.parametrize("model,ok", [
    ("claude-opus-4-8", True),
    ("claude-sonnet-4-5", True),
    ("us.anthropic.claude-sonnet-4-20250514-v1:0", True),
    ("claude-haiku-4-5", False),
    ("gpt-5.6-luna", False),
])
def test_model_supports_anthropic_thinking(model, ok):
    assert model_supports_anthropic_thinking(model) is ok


def test_anthropic_thinking_budget_none_omits(monkeypatch):
    monkeypatch.setenv("HARNESS_CODEX_REASONING_EFFORT", "none")
    assert anthropic_thinking_budget() is None


def test_apply_anthropic_thinking_injects_and_raises_max_tokens(monkeypatch):
    monkeypatch.setenv("HARNESS_CODEX_REASONING_EFFORT", "low")
    body = {"model": "claude-sonnet-4-5", "max_tokens": 1000}
    apply_anthropic_thinking(body, "claude-sonnet-4-5", max_tokens=1000)
    assert body["thinking"] == {"type": "enabled", "budget_tokens": 4096}
    assert body["max_tokens"] > 4096


def test_apply_anthropic_thinking_skips_haiku(monkeypatch):
    monkeypatch.setenv("HARNESS_CODEX_REASONING_EFFORT", "high")
    body = {"model": "claude-haiku-4-5", "max_tokens": 8000}
    apply_anthropic_thinking(body, "claude-haiku-4-5", max_tokens=8000)
    assert "thinking" not in body


@pytest.mark.parametrize("text", [
    "Reasoning is mandatory for this model",
    "HTTP 400: reasoning cannot be disabled",
    "thinking is required when tools are present",
    "REASONING IS MANDATORY",
])
def test_is_reasoning_mandatory_error_true(text):
    assert is_reasoning_mandatory_error(text) is True


@pytest.mark.parametrize("text", [
    None,
    "",
    "   ",
    "cannot be disabled",
    "streaming cannot be disabled",
    "HTTP 400: invalid_request — unknown parameter foo",
    "context length exceeded",
    "rate limit",
])
def test_is_reasoning_mandatory_error_false(text):
    assert is_reasoning_mandatory_error(text) is False


@pytest.fixture
def luna_registry(monkeypatch, tmp_path):
    """One enabled worker row, stamped by the real Puppetmaster registry code."""
    path = tmp_path / "models.json"
    path.write_text(json.dumps({"models": [{
        "id": "agentic/openai-codex/gpt-5.6-luna", "adapter": "agentic",
        "adapter_model_name": "gpt-5.6-luna",
        "payload_defaults": {"provider": "openai-codex", "model": "gpt-5.6-luna"},
    }]}), encoding="utf-8")
    monkeypatch.setenv("PUPPETMASTER_MODELS_PATH", str(path))
    monkeypatch.setattr("harness.auto_registry.ensure_keyed_provider_registry_health",
                        lambda: {"ready": True})
    monkeypatch.setattr("harness.auto_registry.keyed_agentic_providers", lambda: {"openai-codex"})
    monkeypatch.setattr("harness.swarm_model_pin._settings_enabled_specs", lambda: None)


@pytest.mark.parametrize("model, setting, chosen, expected", [
    ("gpt-5.6-luna", "auto", None, "medium"),
    ("gpt-5.6-luna", "high", None, "high"),
    ("gpt-5.6-luna", "low", "xhigh", "xhigh"),
    ("GPT Luna Max", "low", None, "max"),
])
def test_a_pinned_swarm_worker_runs_at_the_chosen_effort(
        luna_registry, monkeypatch, model, setting, chosen, expected):
    from puppetmaster.swarm_reasoning import apply_swarm_reasoning

    from harness.swarm_model_pin import resolve_swarm_model_pin
    from pmharness.bridge import _payload_with_swarm_reasoning
    from pmharness.intent import DriverIntent

    monkeypatch.setenv("HARNESS_SWARM_REASONING_EFFORT", setting)
    fields = resolve_swarm_model_pin(model, allowed_adapters=["agentic"])["pin_fields"]
    payload = _payload_with_swarm_reasoning(
        fields, DriverIntent(action="run_swarm", goal="g", reasoning_effort=chosen))
    launched = apply_swarm_reasoning(dict(payload), payload, adapter="agentic")
    assert launched["reasoning_effort"] == expected


@pytest.mark.parametrize("model, expected", [("gpt-5.6-luna", ""), ("GPT Luna Max", "max")])
def test_a_code_worker_pin_names_only_an_effort_the_user_wrote(luna_registry, model, expected):
    from harness.swarm_model_pin import resolve_agentic_model_pin

    pin, error = resolve_agentic_model_pin(model)
    assert error == ""
    assert pin.reasoning_effort == expected
