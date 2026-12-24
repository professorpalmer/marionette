"""Faults of the worker registry, the local models and the model lists (mn743, round 1)."""
from __future__ import annotations

import json
import time

import pytest

import harness.auto_registry as ar
import harness.local_model_manager as lmm
import harness.model_fetch as mf
import harness.providers as prov
from harness import registry_wizard
from harness.local_models import load_state, parse_command, save_state


# -- the worker registry ------------------------------------------------------

def test_two_providers_of_one_model_get_two_ids(tmp_path, monkeypatch):
    path = tmp_path / "marionette-models.json"
    monkeypatch.setenv("PUPPETMASTER_MODELS_PATH", str(path))
    monkeypatch.setenv("PMHARNESS_LIVE_MODELS", "0")
    monkeypatch.setenv("HARNESS_LIVE_PRICES", "0")
    monkeypatch.setattr(prov, "PROVIDERS", tuple(prov.get_provider(n) for n in ("zai", "opencode-go")))
    monkeypatch.setattr(registry_wizard, "get_provider_key", lambda _p: "k")
    monkeypatch.setattr(ar, "_enabled_picker_models", lambda _name: [])

    assert ar.sync_agentic_registry()["synced"] is True
    rows = json.loads(path.read_text(encoding="utf-8"))["models"]
    ids = [row["id"] for row in rows]
    assert len(ids) == len(set(ids))
    glm = {row["id"]: row["payload_defaults"]["provider"] for row in rows if row["adapter_model_name"] == "glm-5.3"}
    assert glm == {"agentic/glm-5.3": "zai", "agentic/opencode-go/glm-5.3": "opencode-go"}
    # A model of one provider only keeps its short id.
    assert "agentic/kimi-k3" in ids


# -- the local models ---------------------------------------------------------

@pytest.fixture
def manager(tmp_path):
    return lmm.LocalModelManager(
        root=str(tmp_path / "local-models"), catalog={"models": []},
        probe_transport=lambda *_a, **_k: {
            "status": 200, "payload": {"data": [{"id": "m", "context_length": 4096}]}},
    )


@pytest.mark.parametrize("target, spec, left", [
    ("model", "local:managed/foo", ""),
    ("runtime", "local:managed/foo", ""),
    ("all", "local:managed/foo", ""),
    ("model", "local:mine/foo", "local:mine/foo"),
])
def test_a_removed_managed_part_is_not_the_active_model(manager, target, spec, left):
    state = load_state(manager.root)
    state["active_spec"] = spec
    save_state(state, manager.root)
    assert manager.remove(target)["active_spec"] == left
    assert load_state(manager.root)["active_spec"] == left


@pytest.mark.parametrize("value, kept", [(-5, None), (0, None), (True, None), ("x", None), (8192, 8192), ("8192", 8192)])
def test_the_state_keeps_only_a_positive_window(tmp_path, value, kept):
    root = str(tmp_path)
    save_state({"externals": [{"id": "mine", "context_length": value}],
                "managed": {"process": {"pid": 1, "context_length": value}}}, root)
    state = load_state(root)
    assert state["externals"][0]["context_length"] == kept
    assert state["managed"]["process"]["context_length"] == kept


@pytest.mark.parametrize("value, kept", [(-5, 4096), (True, 4096), (None, 4096), (8192, 8192)])
def test_a_wrong_window_does_not_hide_the_one_of_the_server(manager, value, kept):
    url = "http://127.0.0.1:11434/v1"
    command = parse_command({"type": "save_external", "url": url, "context_length": value})
    for window in (command.get("context_length"), value):
        saved = manager.save_external(url, context_length=window)["externals"]
        assert saved[0]["context_length"] == kept


# -- the model lists ----------------------------------------------------------

def test_a_list_from_the_future_is_not_fresh():
    now = time.time()
    assert mf._is_fresh({"fetched_at": now + 10 * mf._CACHE_TTL}, now) is False
    assert mf._is_fresh({"fetched_at": now + 60}, now) is False
    assert mf._is_fresh({"fetched_at": now}, now) is True
    assert mf._is_fresh({"fetched_at": now - mf._CACHE_TTL}, now) is False


@pytest.mark.parametrize("name", ["claude-code", "cursor-cli", "local"])
def test_a_provider_without_an_address_gives_its_fixed_list(monkeypatch, name):
    def no_request(*_a, **_k):
        raise AssertionError("no request in a test")

    monkeypatch.setattr(registry_wizard, "urlopen_once", no_request)
    monkeypatch.setattr(registry_wizard, "get_provider_key", lambda _p: "k")
    provider = prov.get_provider(name)
    reply = registry_wizard.probe_provider(provider, "k")
    assert reply["source"] == "static" and "unknown url type" in reply["error"]
    assert [m["id"] for m in reply["models"]] == list(provider.pilot_models)
    assert registry_wizard.get_valid_models_for_provider(provider) == list(provider.pilot_models)
