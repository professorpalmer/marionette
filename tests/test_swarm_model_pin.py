from __future__ import annotations

"""Swarm model pins resolve against the keyed agentic catalog (or demote)."""

import json



def test_resolve_opencode_go_deepseek_flash_pin_against_v4_registry(
    monkeypatch, tmp_path,
):
    """Picker/live id deepseek-flash must pin the curated v4-flash worker row."""
    models_path = tmp_path / "models.json"
    models_path.write_text(
        json.dumps(
            {
                "models": [
                    {
                        "id": "agentic/deepseek-v4-flash",
                        "adapter": "agentic",
                        "adapter_model_name": "deepseek-v4-flash",
                        "capability_score": 66,
                        "payload_defaults": {
                            "provider": "opencode-go",
                            "model": "deepseek-v4-flash",
                        },
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("PUPPETMASTER_MODELS_PATH", str(models_path))
    monkeypatch.setattr(
        "harness.auto_registry.ensure_keyed_provider_registry_health",
        lambda: {"ready": True},
    )
    monkeypatch.setattr(
        "harness.auto_registry.keyed_agentic_providers",
        lambda: {"opencode-go"},
    )
    monkeypatch.setattr(
        "harness.swarm_model_pin._settings_enabled_specs",
        lambda: ["opencode-go:deepseek-flash"],
    )
    monkeypatch.setattr(
        "puppetmaster.model_registry.apply_model_pin",
        lambda payload, model, *, adapter, registry=None: {
            **(payload or {}),
            "model": "deepseek-v4-flash",
            "provider": "opencode-go",
            "pinned_model": "agentic/deepseek-v4-flash",
            "pinned_adapter_model_name": "deepseek-v4-flash",
        },
    )

    from harness.swarm_model_pin import resolve_agentic_model_pin, resolve_swarm_model_pin

    for pin in (
        "opencode-go:deepseek-flash",
        "deepseek-flash",
        "agentic/deepseek-flash",
        "opencode-go:deepseek-v4-flash",
    ):
        out = resolve_swarm_model_pin(pin, allowed_adapters=["agentic"])
        assert out["demoted"] is False, out
        assert out["resolved"] == "agentic/deepseek-v4-flash"
        assert out["pin_fields"]["model"] == "deepseek-v4.1-flash"
        pin_obj, err = resolve_agentic_model_pin(pin)
        assert err == ""
        assert pin_obj is not None
        assert pin_obj.model == "deepseek-v4.1-flash"
        assert pin_obj.router_model_id == "agentic/deepseek-v4-flash"



def test_resolve_gpt56_astra_pin_does_not_remap_to_gpt6_astra(monkeypatch, tmp_path):
    """A GPT 5.6 Astra typo must not silently select GPT 6 Astra."""
    models_path = tmp_path / "models.json"
    models_path.write_text(
        json.dumps(
            {
                "models": [
                    {
                        "id": "agentic/openai-codex/gpt-5.6-sol",
                        "adapter": "agentic",
                        "adapter_model_name": "gpt-5.6-sol",
                        "payload_defaults": {"provider": "openai-codex"},
                    },
                    {
                        "id": "agentic/openai-codex/gpt-6-astra",
                        "adapter": "agentic",
                        "adapter_model_name": "gpt-6-astra",
                        "payload_defaults": {"provider": "openai-codex"},
                    },
                ]
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("PUPPETMASTER_MODELS_PATH", str(models_path))
    monkeypatch.setattr(
        "harness.auto_registry.ensure_keyed_provider_registry_health",
        lambda: {"ready": True},
    )
    monkeypatch.setattr(
        "harness.auto_registry.keyed_agentic_providers",
        lambda: {"openai-codex"},
    )
    monkeypatch.setattr(
        "harness.model_visibility.get_enabled",
        lambda: [
            "openai-codex:gpt-5.6-sol",
            "openai-codex:gpt-6-astra",
        ],
    )

    def _fake_pin(payload, model, *, adapter, registry=None):
        if adapter != "agentic":
            return {**(payload or {}), "model": model}
        if model in (
            "gpt-6-astra",
            "openai-codex/gpt-6-astra",
            "agentic/openai-codex/gpt-6-astra",
        ):
            return {
                **(payload or {}),
                "model": "gpt-6-astra",
                "provider": "openai-codex",
                "pinned_model": "agentic/openai-codex/gpt-6-astra",
                "pinned_adapter_model_name": "gpt-6-astra",
            }
        if model in (
            "gpt-5.6-sol",
            "openai-codex/gpt-5.6-sol",
            "agentic/openai-codex/gpt-5.6-sol",
        ):
            return {
                **(payload or {}),
                "model": "gpt-5.6-sol",
                "provider": "openai-codex",
                "pinned_model": "agentic/openai-codex/gpt-5.6-sol",
                "pinned_adapter_model_name": "gpt-5.6-sol",
            }
        return {**(payload or {}), "model": model}

    monkeypatch.setattr("puppetmaster.model_registry.apply_model_pin", _fake_pin)
    monkeypatch.setattr(
        "harness.swarm_worker_allowlist.resolve_swarm_worker_allowlist",
        lambda **_k: {
            "allowed_adapters": ["agentic"],
            "prefer_plan_billed": False,
            "primary_adapter": "agentic",
        },
    )

    from harness.swarm_model_pin import resolve_agentic_model_pin, resolve_swarm_model_pin

    out = resolve_swarm_model_pin("agentic/openai-codex/gpt-5.6-astra")
    assert out["demoted"] is True
    assert out["resolved"] == ""
    assert out["pin_fields"] == {}
    pin, error = resolve_agentic_model_pin("agentic/openai-codex/gpt-5.6-astra")
    assert pin is None
    assert "not in keyed worker registry" in error

    exact = resolve_swarm_model_pin("agentic/openai-codex/gpt-6-astra")
    assert exact["demoted"] is False
    assert exact["resolved"] == "agentic/openai-codex/gpt-6-astra"
