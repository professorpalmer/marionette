from __future__ import annotations

"""Keys-only product contract: one Full stack Settings key, no Cursor install.

Hermetic — no network, no cursor/claude binary, no CURSOR_API_KEY.
"""

import json
from unittest.mock import patch



def _clear_platform_env(monkeypatch):
    monkeypatch.delenv("CURSOR_API_KEY", raising=False)
    monkeypatch.delenv("HARNESS_EDIT_ENGINE", raising=False)
    for k in (
        "OPENAI_API_KEY", "ANTHROPIC_API_KEY", "GEMINI_API_KEY", "GOOGLE_API_KEY",
        "OPENROUTER_API_KEY", "OPENCODE_GO_API_KEY", "OPENAI_CODEX_TOKEN",
        "AWS_BEARER_TOKEN_BEDROCK", "AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY",
        "DEEPSEEK_API_KEY", "XAI_API_KEY", "ZAI_API_KEY", "GLM_API_KEY",
        "MINIMAX_API_KEY", "NVIDIA_API_KEY", "NOUS_API_KEY", "HERMES_API_KEY",
    ):
        monkeypatch.delenv(k, raising=False)


def _only(*names):
    keyed = set(names)

    def _get_provider_key(provider):
        return ("fake-key-" + provider.name) if provider.name in keyed else None

    return _get_provider_key



def test_stale_cursor_cli_toggles_do_not_starve_openrouter_catalog(monkeypatch, tmp_path):
    models_path = tmp_path / "models.json"
    vis_store = tmp_path / "visibility.json"
    vis_store.write_text(json.dumps({
        "enabled": ["cursor-cli:cursor-grok-4.5-high", "cursor-cli:composer-2.5"],
    }), encoding="utf-8")
    monkeypatch.setenv("PUPPETMASTER_MODELS_PATH", str(models_path))
    monkeypatch.setenv("HARNESS_LIVE_PRICES", "0")
    monkeypatch.setenv("HARNESS_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setattr(
        "harness.model_visibility._store_path", lambda: str(vis_store),
    )
    _clear_platform_env(monkeypatch)

    live = ["moonshotai/kimi-k3", "z-ai/glm-5.2", "xiaomi/mimo-v2-flash"]

    with patch("harness.registry_wizard.get_provider_key", _only("openrouter")), \
         patch("harness.keys.get_disconnected", lambda: set()), \
         patch("harness.model_fetch.fetch_models", lambda *_a, **_k: list(live)):
        from harness.auto_registry import ensure_keyed_provider_registry_health
        report = ensure_keyed_provider_registry_health()

    assert report["ready"] is True
    assert "openrouter" in report["providers"]
    models = json.loads(models_path.read_text(encoding="utf-8"))["models"]
    agentic = [m for m in models if m.get("adapter") == "agentic"]
    assert agentic
    assert {m["payload_defaults"]["provider"] for m in agentic} == {"openrouter"}
    ids = {m["id"] for m in agentic}
    assert any("kimi" in mid or "glm" in mid or "deepseek" in mid for mid in ids)
    assert not any("mimo" in mid for mid in ids)
