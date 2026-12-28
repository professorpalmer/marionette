"""Tests for context_window live-OpenRouter resolution. Hermetic: the live
source is disabled (PMHARNESS_OR_LIVE_WINDOWS=0) or monkeypatched, so CI never
touches the network. Behavior contracts, not frozen values.
"""
import pytest


@pytest.fixture(autouse=True)
def _no_network(monkeypatch, tmp_path):
    # No list of a provider: these tests read the later sources.
    import harness.model_fetch as mf
    monkeypatch.setattr(mf, "_cache_path", lambda: str(tmp_path / "lists.json"))
    monkeypatch.setattr(mf, "_RECORD_MEM", {})
    # Default: live source off -> resolution falls back to catalog then floor.
    monkeypatch.setenv("PMHARNESS_OR_LIVE_WINDOWS", "0")
    # Reset the in-process memo between tests.
    import pmharness.registry as reg
    monkeypatch.setattr(reg, "_CW_MEM", None, raising=False)


@pytest.mark.parametrize("live_map, query, expected", [
    # The catalog says glm-5.2 = 200K. The live map says 1M, so live wins.
    pytest.param({"z-ai/glm-5.2": 1048576}, "glm-5.2", 1048576, id="glm-5.2-bare"),
    pytest.param({"z-ai/glm-5.2": 1048576}, "openrouter:z-ai/glm-5.2", 1048576,
                 id="glm-5.2-provider-model-spec"),
    pytest.param({"z-ai/glm-5.3": 1048576}, "glm-5.3", 1048576, id="glm-5.3-bare-over-static"),
    pytest.param({"z-ai/glm-5.3": 1048576}, "zai:glm-5.3", 1048576, id="glm-5.3-zai-over-static"),
])
def test_live_map_wins(monkeypatch, live_map, query, expected):
    import pmharness.registry as reg
    monkeypatch.setenv("PMHARNESS_OR_LIVE_WINDOWS", "1")
    monkeypatch.setattr(reg, "_CW_MEM", None, raising=False)
    monkeypatch.setattr(reg, "_live_windows", lambda: live_map)
    assert reg.context_window(query) == expected



def test_native_slash_id_is_not_explicit_openrouter(monkeypatch):
    import pmharness.registry as reg
    monkeypatch.setattr(reg, "_live_windows", lambda: {})
    assert reg._explicit_openrouter_slug("native/qwen3-coder-30b") == ""
    # Ordinary floor / static path — not the OR zero-window fail-closed path.
    assert reg.context_window("native/totally-unknown-xyz") == 200000
    assert reg.metadata_source("native/totally-unknown-xyz") == "unknown"


def test_id_only_openrouter_metadata_does_not_use_static_128k(monkeypatch):
    """deepseek/deepseek-v4-flash-0731 id-only cache must not inherit the V4 family table."""
    import pmharness.registry as reg

    slug = "deepseek/deepseek-v4-flash-0731"
    monkeypatch.setattr(reg, "_live_windows", lambda: {})
    monkeypatch.setattr(reg, "_PRICE_MEM", {})
    monkeypatch.setattr(
        reg,
        "_cached_openrouter_metadata",
        lambda name: {"id": slug, "source": "stale-live"},
    )
    monkeypatch.setattr(reg, "_try_refresh_openrouter_rich_metadata", lambda name: None)

    assert reg._static_window(slug) == 1000000  # family table still exists…
    assert reg.context_window(slug) == 0       # …but explicit OR must not use it
    assert reg.metadata_source(slug) == "unknown"
    with pytest.raises(ValueError, match="metadata unavailable"):
        reg.apply_context_window(slug)
