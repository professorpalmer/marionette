"""Tests for persistent provider disconnect + per-workspace model memory."""
import importlib

import pytest
import os


@pytest.fixture
def state_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("HARNESS_STATE_DIR", str(tmp_path))
    # A reload of harness.server builds its config from env. Keep it offline.
    monkeypatch.setenv("HARNESS_DRIVER", "stub-oracle-v2")
    return tmp_path


@pytest.fixture
def keys_mod(state_dir):
    """harness.keys reloaded on the test state dir."""
    from harness import keys as K
    importlib.reload(K)
    return K



def test_workspace_driver_memory(state_dir):
    import harness.server as srv
    importlib.reload(srv)

    repoA = "/Users/test/repoA"
    repoB = "/Users/test/repoB"
    srv._save_workspace_driver(repoA, "anthropic:claude-opus-4-8")
    srv._save_workspace_driver(repoB, "openrouter:openai/gpt-5.5")
    assert srv._get_workspace_driver(repoA) == "anthropic:claude-opus-4-8"
    assert srv._get_workspace_driver(repoB) == "openrouter:openai/gpt-5.5"
    # Overwrite preserves the other.
    srv._save_workspace_driver(repoA, "openai:gpt-5.4")
    assert srv._get_workspace_driver(repoA) == "openai:gpt-5.4"
    assert srv._get_workspace_driver(repoB) == "openrouter:openai/gpt-5.5"



def test_disconnect_authoritative_over_stored_and_env_key(monkeypatch, keys_mod):
    """The killer case: a disconnected provider with BOTH a stored key and a
    shell-exported env key must read as fully disconnected across every accessor,
    and survive a restart. This is the race-proof gate at Provider.key()."""
    K = keys_mod
    from harness import providers as prov
    importlib.reload(prov)
    from harness import registry_wizard as rw
    importlib.reload(rw)

    # Stored key + shell-exported env key both present.
    K.set_api_key("openrouter", "sk-or-stored-1234")
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or-shell-5678")

    # Disconnect.
    K.clear_api_key("openrouter")

    p = prov.get_provider("openrouter")
    assert p.key() is None
    assert p.available is False
    assert rw.get_provider_key(p) is None
    assert K.get_api_key_status("openrouter")["has_key"] is False
    assert "openrouter" not in {x.name for x in prov.available_providers()}

    # Simulate restart: shell re-exports the key; disconnect must still hold.
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or-shell-5678")
    assert p.available is False


def test_disconnect_clears_env_backed_cache(monkeypatch, keys_mod):
    """Disconnect must drop the env cache so Settings can show a paste field."""
    K = keys_mod

    monkeypatch.setenv("OPENCODE_GO_API_KEY", "go-old-key-1234")
    K.snapshot_env_keys()
    assert K.provider_has_env("opencode-go") is True
    K.clear_api_key("opencode-go")
    assert K.provider_has_env("opencode-go") is False
    assert "OPENCODE_GO_API_KEY" not in os.environ
