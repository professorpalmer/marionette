"""Faults of the model catalog, the worker registry and the local models (mn743)."""
from __future__ import annotations

import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

import harness.auto_registry as ar
import harness.local_model_manager as lmm
import harness.marionette_registry as reg
import harness.model_fetch as mf
import harness.model_visibility as mv
import harness.providers as prov
from harness import credential_pool, diag, keys, registry_wizard
from harness.api import providers as api
from harness.api import registry as registry_api
from harness.local_models import load_state, save_state, state_path


@pytest.fixture
def cache(tmp_path, monkeypatch):
    """An empty list cache, and no key but the ones of the test."""
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.setenv("PMHARNESS_LIVE_MODELS", "1")
    path = tmp_path / "provider_models_cache.json"
    monkeypatch.setattr(mf, "_cache_path", lambda: str(path))
    for name in ("_MEM", "_RECORD_MEM", "_MEM_AT", "_FAILED_AT", "_LAST_ERROR"):
        monkeypatch.setattr(mf, name, {})
    return path


def _only_provider(monkeypatch, name, key="k"):
    provider = prov.get_provider(name)
    monkeypatch.setattr(type(provider), "key", lambda self: key if self.name == name else None)
    monkeypatch.setattr(prov, "available_providers", lambda: [provider])
    return provider


# -- the catalog --------------------------------------------------------------

@pytest.mark.parametrize("secret", ["secret-日", "secret-a\nb"])
@pytest.mark.parametrize("name", ["zai", "opencode-go"])
def test_a_key_that_no_header_can_hold_is_not_in_the_error(cache, monkeypatch, name, secret):
    logged = []
    monkeypatch.setattr(diag, "_get_logger", lambda: SimpleNamespace(
        warning=lambda text, *args: logged.append(text % args), info=lambda *args: None))
    # The real client builds the header, on a port of this machine that is closed.
    monkeypatch.setenv("ZAI_BASE_URL", "http://127.0.0.1:9/v1")
    provider = prov.get_provider(name)

    def connect(self):
        self.sock = SimpleNamespace(sendall=lambda data: None, close=lambda: None)

    monkeypatch.setattr("http.client.HTTPConnection.connect", connect)
    monkeypatch.setattr("http.client.HTTPSConnection.connect", connect)
    assert mf.fetch_model_records(provider, secret, force=True) == []
    error = mf.last_fetch_error(name)
    assert "header" in error
    assert "secret" not in error
    assert logged and not any("secret" in line for line in logged)

    probed = registry_wizard.probe_provider(provider, secret)
    assert "header" in probed["error"]
    assert "secret" not in probed["error"]


@pytest.mark.parametrize("text", ["[]", '"x"', "7"])
def test_a_list_cache_that_is_no_object_does_not_stop_the_catalog(cache, monkeypatch, text):
    cache.write_text(text, encoding="utf-8")
    _only_provider(monkeypatch, "openai")
    monkeypatch.setattr(mf, "_fetch_provider_models", lambda _p, _k: ["gpt-live"])
    status, body = api.get_models_catalog()
    assert status == 200
    assert "openai:gpt-live" in [row["spec"] for row in body["catalog"]]
    assert set(mf._read_cache()) == {"openai"}


def test_an_odd_time_in_the_list_cache_is_an_old_list(cache, monkeypatch):
    cache.write_text(json.dumps({"openai": {"fetched_at": "today", "models": ["old"]}}), encoding="utf-8")
    monkeypatch.setattr(mf, "_fetch_provider_models", lambda _p, _k: ["gpt-live"])
    assert mf.fetch_models(prov.get_provider("openai"), "k") == ["gpt-live"]


def test_a_price_that_is_no_object_does_not_stop_the_catalog(cache, monkeypatch):
    _only_provider(monkeypatch, "opencode-go")
    monkeypatch.setattr(mf, "_get", lambda *_a: {"data": [{"id": "glm-5.3", "pricing": "free"}]})
    status, body = api.get_models_catalog()
    assert status == 200
    assert [row["spec"] for row in body["catalog"]] == ["opencode-go:glm-5.3"]


def test_the_public_list_keeps_what_another_thread_stored(cache, monkeypatch):
    def get(*_a):
        # Another provider stores its list while the public one is on its way.
        mf._write_cache({"openai": {"fetched_at": 1, "models": ["gpt-live"]}})
        return {"data": [{"id": "z-ai/glm-5.3"}]}

    monkeypatch.setattr(mf, "_get", get)
    assert mf._fetch_openrouter_public_ids() == ["z-ai/glm-5.3"]
    assert set(mf._read_cache()) == {"openai", "openrouter_public"}


# -- the choice of the user ---------------------------------------------------

@pytest.fixture
def services(tmp_path, monkeypatch):
    store = tmp_path / "models.json"
    monkeypatch.setattr(mv, "_store_path", lambda: str(store))
    monkeypatch.setattr(ar, "sync_agentic_registry_safe", lambda force=False: None)
    mv.set_enabled(["openai:mine"])
    return api.ProviderServices(
        cfg=SimpleNamespace(driver="openai:mine"),
        diag=lambda *_a, **_k: None,
        parse_bool=bool,
        resync_driver_after_model_curation=lambda: {},
        driver_provider_available=lambda _d: True,
        resolve_available_driver=lambda: None,
        rebuild_pilot_and_session=lambda: None,
    )


@pytest.mark.parametrize("post, body", [
    (api.post_models_toggle, []),
    (api.post_models_toggle, {"spec": 7}),
    (api.post_models_set, []),
    (api.post_models_set, {"enabled": "abc"}),
    (api.post_models_set, {"enabled": 7}),
    (api.post_models_set, {}),
    (api.post_models_set, {"enabled": None}),
    (api.post_models_set, {"enabled": 0}),
    (api.post_models_set, {"enabled": ""}),
    (api.post_models_set, {"enabled": {}}),
])
def test_a_body_of_a_wrong_kind_changes_no_choice(services, post, body):
    status, reply = post(body, services)
    assert status == 400 and reply["error"]
    assert mv.get_enabled() == ["openai:mine"]


def test_an_empty_list_clears_the_choice(services):
    assert api.post_models_set({"enabled": []}, services)[0] == 200
    assert mv.get_enabled() == []


def test_a_routing_file_with_a_byte_order_mark_keeps_its_scores():
    path = Path(registry_wizard.get_routing_file_path())
    path.write_text(json.dumps({"overrides": {"plan": 11}, "routing_policy": "quality"}), encoding="utf-8-sig")
    svc = registry_api.RegistryServices(diag=lambda *_a, **_k: None)
    assert registry_api.get_roles(svc)[1]["overrides"] == {"plan": 11}
    status, body = registry_api.post_roles({"overrides": {"explore": 22}}, svc)
    assert status == 200
    assert body["overrides"] == {"plan": 11, "explore": 22}
    assert body["routing_policy"] == "quality"


# -- the worker registry ------------------------------------------------------

@pytest.fixture
def registry(tmp_path, monkeypatch):
    path = tmp_path / "marionette-models.json"
    monkeypatch.setenv("PUPPETMASTER_MODELS_PATH", str(path))
    monkeypatch.setattr(prov, "PROVIDERS", ())
    return path


def _copies(path):
    return list(Path(path).parent.glob(Path(path).name + ".unreadable-*"))


@pytest.mark.parametrize("text", ['{"models": [{"id": "cursor/mine", "adapter": "cursor"}],}', '[{"id": "cursor/mine"}]'])
def test_a_damaged_worker_list_gets_a_copy(registry, text):
    registry.write_text(text, encoding="utf-8")
    assert ar.sync_agentic_registry()["synced"] is True
    assert json.loads(registry.read_text(encoding="utf-8")) == {"models": []}
    assert [copy.read_text(encoding="utf-8") for copy in _copies(registry)] == [text]


def test_a_worker_list_with_a_byte_order_mark_keeps_its_rows(registry):
    rows = [{"id": "cursor/mine", "adapter": "cursor", "note": "x"}]
    registry.write_text(json.dumps({"models": rows}), encoding="utf-8-sig")
    assert ar.sync_agentic_registry()["synced"] is True
    assert json.loads(registry.read_text(encoding="utf-8"))["models"] == rows


@pytest.mark.parametrize("change", [reg.apply_marionette_router_ladder, reg.reconcile_shared_models])
def test_a_cut_write_does_not_empty_the_worker_list(tmp_path, monkeypatch, change):
    path = tmp_path / ".pmharness" / "marionette-models.json"
    shared = tmp_path / ".puppetmaster" / "models.json"
    path.parent.mkdir()
    shared.parent.mkdir()
    path.write_text(json.dumps({"models": [
        {"id": "cursor/grok-4-6", "adapter": "cursor", "capability_score": 1}]}), encoding="utf-8")
    shared.write_text(json.dumps({"models": [{"id": "codex/x", "adapter": "codex"}]}), encoding="utf-8")
    before = path.read_bytes()

    def full_disk(*_a, **_k):
        raise OSError("disk full")

    # Both ways to write stop after the target file was opened.
    monkeypatch.setattr(Path, "write_text", lambda self, *_a, **_k: (open(self, "w").close(), full_disk()))
    monkeypatch.setattr(registry_wizard.json, "dump", full_disk)
    assert "disk full" in change(str(path))["error"]
    assert path.read_bytes() == before


# -- the local models ---------------------------------------------------------

@pytest.fixture
def manager(tmp_path):
    return lmm.LocalModelManager(
        root=str(tmp_path / "local-models"), catalog={"models": []},
        probe_transport=lambda *_a, **_k: {"status": 200, "payload": {"data": [{"id": "m"}]}},
    )


def test_a_damaged_state_file_gets_a_copy(manager):
    path = state_path(manager.root)
    Path(path).write_text('{"externals": [{"id": "mine"}],}', encoding="utf-8")
    manager.cancel()
    assert load_state(manager.root)["externals"] == []
    assert [copy.read_text(encoding="utf-8") for copy in _copies(path)] == ['{"externals": [{"id": "mine"}],}']


def test_a_state_file_with_a_byte_order_mark_keeps_its_servers(manager):
    Path(state_path(manager.root)).write_text('{"externals": [{"id": "mine"}]}', encoding="utf-8-sig")
    manager.cancel()
    assert [item["id"] for item in load_state(manager.root)["externals"]] == ["mine"]


def test_the_keys_of_a_removed_server_are_gone(manager):
    url = "http://127.0.0.1:11434/v1"
    manager.save_external(url, api_key="old-secret-key")
    saved = manager.save_external(url, api_key="new-secret-key")["externals"]
    assert saved[0]["has_key"] is True
    manager.remove(endpoint_id=saved[0]["id"])
    state_dir = Path(os.environ["HARNESS_STATE_DIR"])
    stored = "".join(p.read_text(encoding="utf-8") for p in state_dir.rglob("*.json"))
    assert "secret-key" not in stored
    # After a restart, a new server with the same address has no key.
    credential_pool.clear_pools_for_tests()
    keys.unmark_disconnected(lmm.local_secret_reach(saved[0]["id"]))
    assert manager.save_external(url)["externals"][0]["has_key"] is False


def test_a_look_at_the_managed_server_writes_nothing(manager, monkeypatch):
    monkeypatch.setattr(lmm, "process_matches_identity", lambda *_a: True)
    monkeypatch.setattr(manager, "_probe_health", lambda *_a, **_k: True)
    state = load_state(manager.root)
    state["managed"]["process"] = {"pid": 424242, "port": 1, "healthy": True}
    # Another program on the same file is further with its events.
    state["event_cursor"] = 999
    save_state(state, manager.root)
    before = Path(state_path(manager.root)).read_bytes()
    assert manager.reconcile_process()["managed"]["process"]["healthy"] is True
    assert Path(state_path(manager.root)).read_bytes() == before


def test_the_managed_server_gets_no_keys(manager, tmp_path, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "sk-of-the-user")
    monkeypatch.setenv("HARNESS_TOKEN", "token-of-the-server")
    monkeypatch.setenv("LLAMA_ARG_THREADS", "4")
    for kind in ("runtime", "model"):
        (tmp_path / kind).write_text("x", encoding="utf-8")
        manager._set_component(kind, status="ready", path=str(tmp_path / kind))
    seen = {}

    def popen(argv, env, **_k):
        seen.update(env)
        raise OSError("no start in a test")

    manager.popen = popen
    with pytest.raises(lmm.LocalModelError):
        manager.start()
    # Only the names, so a failure does not print the environment.
    names = {"LLAMA_ARG_THREADS", "MARIONETTE_LOCAL_NONCE", "OPENAI_API_KEY", "HARNESS_TOKEN"} & set(seen)
    assert names == {"LLAMA_ARG_THREADS", "MARIONETTE_LOCAL_NONCE"}
