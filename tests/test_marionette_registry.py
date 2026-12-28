"""Marionette-isolated models registry + router ladder."""
from __future__ import annotations

import json

from harness.marionette_registry import (
    apply_marionette_router_ladder,
    boot_marionette_registry,
)



def test_ladder_matches_flattened_live_ids_and_aliases(tmp_path, monkeypatch):
    """OpenCode Go catalogs use flattened ids + adapter_model_name aliases."""
    dest = tmp_path / "marionette-models.json"
    dest.write_text(
        json.dumps(
            {
                "version": 1,
                "models": [
                    {
                        "id": "agentic/kimi-k3",
                        "adapter": "agentic",
                        "adapter_model_name": "kimi-k3",
                        "capability_score": 50,
                        "tags": ["code", "tools"],
                        "payload_defaults": {"provider": "opencode-go"},
                    },
                    {
                        "id": "agentic/grok-4.6",
                        "adapter": "agentic",
                        "adapter_model_name": "grok-4.6",
                        "capability_score": 50,
                        "tags": ["code"],
                        "payload_defaults": {"provider": "opencode-go"},
                    },
                    {
                        "id": "agentic/grok-4.5",
                        "adapter": "agentic",
                        "adapter_model_name": "grok-4.5",
                        "capability_score": 50,
                        "tags": ["code"],
                        "payload_defaults": {"provider": "opencode-go"},
                    },
                    {
                        "id": "agentic/deepseek-v4-pro",
                        "adapter": "agentic",
                        "adapter_model_name": "deepseek-v4-pro",
                        "capability_score": 50,
                        "tags": ["code", "vision", "detailed-vision"],
                        "payload_defaults": {"provider": "opencode-go"},
                    },
                    {
                        "id": "agentic/composer-2-5-fast",
                        "adapter": "agentic",
                        "adapter_model_name": "composer-2.5-fast",
                        "capability_score": 50,
                        "tags": ["code"],
                    },
                    {
                        "id": "agentic/minimax-m3",
                        "adapter": "agentic",
                        "adapter_model_name": "minimax-m3",
                        "capability_score": 99,
                        "tags": ["code"],
                    },
                ],
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("PUPPETMASTER_MODELS_PATH", str(dest))
    report = apply_marionette_router_ladder(str(dest))
    assert "agentic/moonshotai/kimi-k3" not in report.get("missing", [])
    data = json.loads(dest.read_text(encoding="utf-8"))
    by_id = {m["id"]: m for m in data["models"]}
    assert by_id["agentic/kimi-k3"]["capability_score"] == 98
    assert "vision" in by_id["agentic/kimi-k3"]["tags"]
    assert "detailed-vision" in by_id["agentic/kimi-k3"]["tags"]
    assert by_id["agentic/grok-4.6"]["capability_score"] == 94
    assert "vision" in by_id["agentic/grok-4.6"]["tags"]
    assert by_id["agentic/grok-4.5"]["capability_score"] == 92
    assert "vision" in by_id["agentic/grok-4.5"]["tags"]
    assert by_id["agentic/deepseek-v4-pro"]["capability_score"] == 85
    assert "vision" not in by_id["agentic/deepseek-v4-pro"]["tags"]
    assert "detailed-vision" not in by_id["agentic/deepseek-v4-pro"]["tags"]
    assert by_id["agentic/composer-2-5-fast"]["capability_score"] == 76
    assert "vision" in by_id["agentic/composer-2-5-fast"]["tags"]
    assert by_id["agentic/minimax-m3"]["capability_score"] == 68



def test_boot_and_ladder_never_mutate_shared_models_json(tmp_path, monkeypatch):
    """Shared ~/.puppetmaster/models.json must stay byte-identical across boot."""
    shared = tmp_path / "models.json"
    payload = {
        "version": 1,
        "models": [
            {
                "id": "agentic/moonshotai/kimi-k3",
                "adapter": "agentic",
                "capability_score": 50,
                "tags": ["code"],
            }
        ],
    }
    shared.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    before = shared.read_bytes()
    monkeypatch.setenv("PUPPETMASTER_MODELS_PATH", str(shared))
    monkeypatch.setattr(
        "harness.marionette_registry.shared_puppetmaster_models_path",
        lambda: shared,
    )

    ladder = apply_marionette_router_ladder(str(shared))
    assert ladder.get("skipped") is True
    assert ladder.get("reason") == "not marionette registry"
    boot_marionette_registry()
    assert shared.read_bytes() == before

    isolated = tmp_path / "marionette-models.json"
    isolated.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    monkeypatch.setenv("PUPPETMASTER_MODELS_PATH", str(isolated))
    report = apply_marionette_router_ladder(str(isolated))
    assert report.get("skipped") is not True
    data = json.loads(isolated.read_text(encoding="utf-8"))
    by_id = {m["id"]: m for m in data["models"]}
    assert by_id["agentic/moonshotai/kimi-k3"]["capability_score"] == 98
    assert "vision" in by_id["agentic/moonshotai/kimi-k3"]["tags"]


def test_reconcile_shared_models_adds_new_native_rows_to_existing_registry(tmp_path):
    from harness.marionette_registry import reconcile_shared_models

    isolated = tmp_path / ".pmharness" / "marionette-models.json"
    isolated.parent.mkdir()
    isolated.write_text(
        json.dumps(
            {
                "models": [
                    {
                        "id": "codex/gpt-5-6-luna",
                        "adapter": "codex",
                        "adapter_model_name": "gpt-5.6-luna",
                        "capability_score": 91,
                    },
                    {
                        "id": "agentic/example",
                        "adapter": "agentic",
                        "adapter_model_name": "example",
                    },
                ]
            }
        ),
        encoding="utf-8",
    )
    shared = tmp_path / ".puppetmaster" / "models.json"
    shared.parent.mkdir()
    shared.write_text(
        json.dumps(
            {
                "models": [
                    {
                        "id": "codex/gpt-5-6-luna",
                        "adapter": "codex",
                        "capability_score": 1,
                    },
                    {
                        "id": "codex/gpt-6-astra",
                        "adapter": "codex",
                        "adapter_model_name": "gpt-6-astra",
                        "capability_score": 100,
                    },
                ]
            }
        ),
        encoding="utf-8",
    )

    report = reconcile_shared_models(str(isolated))

    rows = json.loads(isolated.read_text(encoding="utf-8"))["models"]
    by_id = {row["id"]: row for row in rows}
    assert report["merged"] == 1
    assert by_id["codex/gpt-5-6-luna"]["capability_score"] == 91
    assert by_id["codex/gpt-6-astra"]["adapter_model_name"] == "gpt-6-astra"
    assert by_id["agentic/example"]["adapter"] == "agentic"

    from puppetmaster.routing_authority import resolve_and_bind_explicit_pin

    bound = resolve_and_bind_explicit_pin(
        {"model": "codex/gpt-6-astra", "reasoning_effort": "low"},
        adapter="codex",
        registry_path=isolated,
    )
    assert bound["model"] == "gpt-6-astra"
    assert bound["pinned_model"] == "codex/gpt-6-astra"
    assert bound["reasoning_effort"] == "low"
