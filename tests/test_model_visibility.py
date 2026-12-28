"""Tests for model visibility (enabled-set persistence + catalog + picker feed)."""

import pytest


@pytest.fixture
def mv(tmp_path, monkeypatch):
    # Redirect the store to a temp dir so tests never touch the real one.
    import harness.model_visibility as m
    store = tmp_path / "models.json"
    monkeypatch.setattr(m, "_store_path", lambda: str(store))
    return m



def test_enabled_pilots_filters_to_available(mv, monkeypatch):
    import harness.providers as prov
    monkeypatch.setattr(prov, "available_providers", lambda: [prov.get_provider("openrouter")])
    monkeypatch.setattr(prov.get_provider("openrouter").__class__, "key", lambda self: None)
    or_model = prov.get_provider("openrouter").pilot_models[0]
    # Enable one available spec and one for a provider with no key.
    mv.set_enabled([f"openrouter:{or_model}", "anthropic:claude-opus-4-8"])
    pilots = mv.enabled_pilots()
    assert f"openrouter:{or_model}" in pilots
    assert "anthropic:claude-opus-4-8" not in pilots  # no anthropic key -> filtered


def test_promote_newer_family_versions_glm_and_not_mimo(mv):
    promoted = mv.promote_newer_family_versions(
        ["glm-5.2", "z-ai/glm-5.2", "moonshotai/kimi-k3"],
        ["glm-5.3", "z-ai/glm-5.3", "xiaomi/mimo-v2-flash", "glm-4.7"],
    )
    assert "glm-5.3" in promoted
    assert not any("mimo" in item for item in promoted)
    assert "glm-4.7" not in promoted



def test_inherit_family_spec_uses_older_sibling(mv):
    specs = {"z-ai/glm-5.2": (86, 1.0, 3.5, 1000000, ["quality"])}
    assert mv.inherit_family_spec("z-ai/glm-5.3", "z-ai/glm-5.3", specs) == specs["z-ai/glm-5.2"]
    assert mv.inherit_family_spec("xiaomi/mimo-v2-flash", "xiaomi/mimo-v2-flash", specs) is None



def test_go_catalog_row_reads_context_and_billing_whatever_the_live_name(mv, monkeypatch):
    """models.dev fills a Go row's missing context also when the live name is informative.

    Before, the overlay ran only for an id-echo name, so "DeepSeek V4.1 Flash 1017"
    had no context while "MiMo-V2.6-Flash" had one. Billing is the provider's.
    """
    import harness.providers as prov
    from harness import model_fetch, models_dev

    go = prov.get_provider("opencode-go")
    monkeypatch.setattr(prov, "available_providers", lambda: [go])
    monkeypatch.setattr(mv, "provider_models", lambda provider, **_kw: ["deepseek-v4.1-flash", "mimo-v2.6-flash"])
    live = {
        "deepseek-v4.1-flash": {"id": "deepseek-v4.1-flash", "name": "DeepSeek V4.1 Flash 1017",
                                "modalities": {"input": ["text", "image/png"]}},
        "mimo-v2.6-flash": {"id": "mimo-v2.6-flash", "name": "MiMo-V2.6-Flash",
                            "modalities": {"input": ["text", "image/jpeg"]}},
    }
    monkeypatch.setattr(model_fetch, "model_metadata", lambda provider, slug: live.get(slug))
    registry = {"opencode-go": {"models": {
        "deepseek-v4.1-flash": {"name": "DeepSeek V4.1 Flash", "limit": {"context": 1000000}},
        "mimo-v2.6-flash": {"name": "MiMo V2.6 Flash", "limit": {"context": 1048576}},
    }}}
    monkeypatch.setattr(models_dev, "_registry", lambda *, allow_network: registry)
    rows = {row["model"]: row for row in mv.catalog(available_only=True)}
    assert rows["deepseek-v4.1-flash"]["name"] == "DeepSeek V4.1 Flash 1017"
    assert rows["deepseek-v4.1-flash"]["context_window"] == 1000000
    assert rows["mimo-v2.6-flash"]["context_window"] == 1048576
    assert rows["deepseek-v4.1-flash"]["image_input"] is True
    assert rows["mimo-v2.6-flash"]["billing"] == "plan"
