from __future__ import annotations

"""Settings + platform worker allowlist for product swarms."""


_KIMI = "openrouter:moonshotai/kimi-k3"
_GROK = "cursor-cli:cursor-grok-4.5-high"



def test_enabled_specs_do_not_union_full_keyed_catalog_when_curated(monkeypatch):
    """Models toggles are the only discretionary allowlist.

    enabled_pilots() falls back to every keyed vendor model when a curated
    spec misses avail_set. Unioning that list is how toggled-off glm-5.2
    won implement auto-route.
    """
    import harness.model_visibility as mv
    import harness.swarm_worker_allowlist as swa

    monkeypatch.setattr(
        mv,
        "get_enabled",
        lambda: [
            "openai-codex:gpt-5.6-luna",
            "openrouter:google/gemini-3.8-flash",
            "opencode-go:deepseek-v4-flash",
        ],
    )
    monkeypatch.setattr(
        mv,
        "enabled_pilots",
        lambda: [
            "openai-codex:gpt-5.6-luna",
            "openrouter:google/gemini-3.8-flash",
            "opencode-go:deepseek-v4-flash",
            "zai:glm-5.2",
            "openrouter:z-ai/glm-5.2",
        ],
    )
    specs = swa._enabled_or_visible_specs()
    blob = " ".join(specs).lower()
    assert "glm-5.2" not in blob
    assert "glm-5-2" not in blob
    assert "openai-codex:gpt-5.6-luna" in specs
    ids = swa.allowed_model_ids_from_specs(specs)
    id_blob = " ".join(ids).lower()
    assert "glm-5.2" not in id_blob
    assert "glm-5-2" not in id_blob


def test_a_model_that_settings_no_longer_shows_is_no_worker_model(monkeypatch):
    """The provider stopped it, Settings had no row for it, and workers still took it first."""
    import harness.model_fetch as mf
    import harness.model_visibility as mv
    import harness.swarm_model_pin as pin
    import harness.swarm_worker_allowlist as swa

    saved = ["opencode-go:gone", "opencode-go:here", "zai:no-list"]
    monkeypatch.setattr(mv, "get_enabled", lambda: list(saved))
    monkeypatch.setattr(mv, "provider_models", lambda p, **_k: ["here"])
    key = {"value": "k"}
    monkeypatch.setattr("harness.providers.Provider.key", lambda self: key["value"])
    monkeypatch.setattr(mf, "fetch_status", lambda name: {
        "status": "available" if name == "opencode-go" else "empty"})
    assert swa._enabled_or_visible_specs() == ["opencode-go:here", "zai:no-list"]
    assert pin._settings_enabled_specs() == ["opencode-go:here", "zai:no-list"]
    # The list in memory of a provider that lost its key hides nothing, and an old list neither.
    key["value"] = ""
    assert swa._enabled_or_visible_specs() == saved
    key["value"] = "k"
    monkeypatch.setattr(mf, "fetch_status", lambda name: {"status": "stale"})
    assert swa._enabled_or_visible_specs() == saved
