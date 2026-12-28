"""Tests for driver re-resolution: the app must never default to a driver whose
provider is unavailable (e.g. saved driver qwen3-coder-30b routing through a
disconnected OpenRouter).

These test the _resolve_available_driver / _driver_provider_available helpers
directly against a saved _cfg, without reloading harness.server (which would
mutate shared module globals and leak into other tests)."""
import os
import json
import tempfile
import pytest

import harness.server as srv
from harness.config import HarnessConfig


@pytest.fixture(autouse=True)
def _isolate(monkeypatch):
    """Snapshot + restore harness.server's module-level _cfg around each test so
    driver mutations never leak into other tests."""
    monkeypatch.setenv("HARNESS_STATE_DIR", tempfile.mkdtemp())
    # Ambient Cursor CLI login on a developer machine must not steal fallback.
    monkeypatch.delenv("CURSOR_CLI_LOGIN", raising=False)
    monkeypatch.delenv("CURSOR_API_KEY", raising=False)
    monkeypatch.setattr(
        "harness.cursor_cli_auth.is_authenticated",
        lambda: False,
    )
    saved = srv._cfg
    yield
    srv._cfg = saved


def _install_cfg(monkeypatch, enabled, driver, disconnect=None):
    state = os.environ["HARNESS_STATE_DIR"]
    json.dump({"enabled": enabled}, open(os.path.join(state, "models.json"), "w"))
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-real")
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or-...rted")
    # Pin the curated set so ambient ~/.pmharness model visibility cannot
    # insert cursor-cli (or other) specs ahead of the fixtures under test.
    monkeypatch.setattr(
        "harness.model_visibility.get_enabled",
        lambda: list(enabled),
    )
    monkeypatch.setattr(
        "harness.model_visibility.enabled_pilots",
        lambda: list(enabled),
    )
    import importlib
    from harness import keys as K
    importlib.reload(K)
    if disconnect:
        for d in disconnect:
            K.mark_disconnected(d)
    srv._cfg = HarnessConfig(driver=driver, reach="openrouter", state_dir=state)


def test_bare_driver_resolves_when_reach_disconnected(monkeypatch):
    _install_cfg(monkeypatch,
                 enabled=["anthropic:claude-opus-4-8", "anthropic:claude-sonnet-4-5"],
                 driver="qwen3-coder-30b",
                 disconnect=["openrouter"])
    srv._resolve_available_driver()
    assert srv._cfg.driver != "qwen3-coder-30b"
    assert srv._driver_provider_available(srv._cfg.driver)
    assert srv._cfg.driver.startswith("anthropic:")



def test_bare_saved_driver_becomes_its_openrouter_picker_spec(monkeypatch):
    """OpenRouter key only, no curation: a saved bare 'glm-5.2' runs through
    OpenRouter, but the picker showed it as a separate row with "Details
    unknown". The driver must be the picker spec the profile lists."""
    spec = "openrouter:z-ai/glm-5.2"
    pilots = ["openrouter:openai/gpt-6.1-sol", spec]
    _install_cfg(monkeypatch, enabled=pilots, driver="glm-5.2")
    srv._resolve_available_driver()
    assert srv._cfg.driver == spec
    assert srv._available_pilots() == [spec, "openrouter:openai/gpt-6.1-sol"]



@pytest.mark.parametrize("down, expected", [
    ({"openrouter"}, "opencode-go:glm-5.3"), ({"openrouter", "opencode-go"}, "anthropic:m"),
])
def test_a_model_that_does_not_load_gives_the_next_provider(monkeypatch, down, expected):
    """Anthropic goes off. OpenRouter has a key, but its model list is down."""
    enabled = ["anthropic:m", "openrouter:m", "openrouter:n", "opencode-go:glm-5.3"]
    _install_cfg(monkeypatch, enabled=enabled, driver="anthropic:m")
    monkeypatch.setattr(srv, "_driver_provider_available", lambda spec: not spec.startswith("anthropic:"))
    tried, saved = [], []

    def rebuild():
        target = srv._cfg.driver
        tried.append(target)
        if target.split(":")[0] in down:
            srv._cfg.driver = "anthropic:m"  # As rebuild_pilot_and_session does.
            raise RuntimeError(f"could not load model {target!r}")

    monkeypatch.setattr(srv, "_rebuild_pilot_and_session", rebuild)
    monkeypatch.setattr(srv, "_save_workspace_driver", lambda repo, driver: saved.append(driver))
    assert srv._resync_driver_after_model_curation() == {"driver": expected, "changed": expected != "anthropic:m"}
    assert tried == ["openrouter:m", "opencode-go:glm-5.3"]
    assert saved == ([expected] if expected != "anthropic:m" else [])
