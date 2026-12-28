"""Reasoning effort normalization and Codex API mapping."""

from __future__ import annotations

import json

import pytest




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
