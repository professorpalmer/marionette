"""Second round: the second opinion, the wiki connection and the plugin servers."""
from __future__ import annotations

import json
import os
import time
from types import SimpleNamespace
from uuid import uuid4

import pytest

from harness import plugin_registry, wiki_config
from harness.advisor_consult import AdviceStore, AdvisorService
from harness.api import plugins as plugins_api
from harness.api import wiki as wiki_api
from harness.wiki import WikiClient

A = "https://a.example.com"
B = "https://b.example.com"


@pytest.fixture(autouse=True)
def state(tmp_path, monkeypatch):
    root = tmp_path / ".pmharness" / "state"
    root.mkdir(parents=True)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.setenv("HARNESS_STATE_DIR", str(root))
    monkeypatch.setattr(wiki_config, "_DEFAULT_STATE_WIKI", str(root / "wiki.json"))
    monkeypatch.setattr(wiki_config, "_LEGACY_WIKI_FILE", str(root.parent / "wiki.json"))
    for name in ("WIKI_API_BASE", "WIKI_OWNER_TOKEN", "HARNESS_WIKI_URL", "HARNESS_WIKI_TOKEN"):
        # setenv first: monkeypatch then also removes what the code under test sets.
        monkeypatch.setenv(name, "")
    return root


# ---- second opinion ---------------------------------------------------------

def test_a_running_write_keeps_the_cancel_request(state, monkeypatch):
    request_id = str(uuid4())
    seen = []
    real_update = AdviceStore.update

    def update(store, rid, **fields):
        row = real_update(store, rid, **fields)
        seen.append((fields.get("status"), row["status"], row["model"]))
        return row

    def resolver(_pilot_spec):
        service.cancel("session-A", request_id)
        return "p:advisor", SimpleNamespace(chat=lambda messages: None)

    monkeypatch.setattr(AdviceStore, "update", update)
    service = AdvisorService(str(state), resolver=resolver)
    service.start("session-A", request_id, "", [], "p:pilot")
    deadline = time.monotonic() + 20
    while service._active and time.monotonic() < deadline:
        time.sleep(0.01)
    assert seen == [
        ("cancelling", "cancelling", ""),
        ("running", "cancelling", "p:advisor"),
        ("cancelled", "cancelled", "p:advisor"),
    ]


# ---- plugins ----------------------------------------------------------------

def _install(name):
    """Install a plugin and return its namespace."""
    root = plugin_registry.plugins_dir() / name
    root.mkdir(parents=True)
    (root / "plugin.json").write_text(
        json.dumps({"name": "demo", "version": "1.0.0", "description": "x"}), encoding="utf-8")
    return plugin_registry.portable_skill_namespace(name)


def test_disable_keeps_the_servers_of_a_plugin_with_a_longer_name():
    foo = _install("foo")
    other = _install(foo[len("agent-plugin-"):] + "__bar")
    assert other.startswith(foo + "__")
    stopped = []
    mcp = SimpleNamespace(
        _clients={f"{foo}__srv": None, f"{other}__srv": None, "mine": None},
        stop_server=stopped.append)
    status, _body = plugins_api.post_plugins_disable(
        {"id": "foo"}, plugins_api.PluginServices(mcp=mcp))
    assert (status, stopped) == (200, [f"{foo}__srv"])


# ---- wiki connection --------------------------------------------------------

def test_the_route_does_not_give_the_token_to_the_next_host():
    wiki_api.post_wiki_config({"api_base": A, "owner_token": "secret"})
    assert wiki_api.post_wiki_config({"api_base": ""}) == (
        200, {"api_base": "", "has_token": False})
    assert wiki_api.post_wiki_config({"api_base": B}) == (
        200, {"api_base": B, "has_token": False})


def test_a_cleared_base_clears_the_token(state):
    wiki_config.set_wiki_config(A, "secret")
    wiki_config.set_wiki_config("")
    assert "secret" not in (state / "wiki.json").read_text(encoding="utf-8")
    assert not os.environ.get("WIKI_OWNER_TOKEN")


def test_a_token_that_is_saved_before_its_base_stays():
    wiki_config.set_wiki_config(owner_token="new")
    assert wiki_config.set_wiki_config(B) == {"api_base": B, "has_token": True}


def test_prepared_pages_without_a_session_give_409():
    svc = wiki_api.WikiServices(cfg=None, get_pilot=lambda: None)
    status, body = wiki_api.post_wiki_ingest_prepared({"pages": [{"title": "t"}]}, svc)
    assert (status, body["ok"], body["code"]) == (409, False, "pilot_not_ready")
    assert body["error"]


@pytest.mark.skipif(os.name == "nt", reason="POSIX file modes")
@pytest.mark.parametrize("left_over", [False, True])
def test_the_temp_file_with_the_token_is_owner_only(state, monkeypatch, left_over):
    if left_over:
        (state / "wiki.json.tmp").write_text("", encoding="utf-8")
        (state / "wiki.json.tmp").chmod(0o644)
    else:
        # The mode must be right even when the chmod fails.
        monkeypatch.setattr(wiki_config, "restrict_to_owner", lambda path: False)
    modes = []
    real_dump = json.dump

    def dump(cfg, f):
        modes.append(os.fstat(f.fileno()).st_mode & 0o777)
        real_dump(cfg, f)

    monkeypatch.setattr(wiki_config.json, "dump", dump)
    old = os.umask(0o022)
    try:
        wiki_config.set_wiki_config(A, "secret")
    finally:
        os.umask(old)
    assert modes == [0o600]
    assert (state / "wiki.json").stat().st_mode & 0o777 == 0o600


@pytest.mark.parametrize("state_dir_is_set", [True, False])
def test_a_legacy_config_moves_to_the_state_dir(state, monkeypatch, state_dir_is_set):
    if not state_dir_is_set:
        monkeypatch.delenv("HARNESS_STATE_DIR")
    cfg = dict(api_base=A, owner_token="secret")
    legacy = state.parent / "wiki.json"
    legacy.write_text(json.dumps(cfg), encoding="utf-8")
    wiki_config.load_wiki_config_on_startup()
    assert json.loads((state / "wiki.json").read_text(encoding="utf-8")) == cfg
    assert os.environ["WIKI_OWNER_TOKEN"] == "secret"
    assert not legacy.exists()


def test_a_legacy_config_stays_when_the_move_fails(state, monkeypatch):
    legacy = state.parent / "wiki.json"
    legacy.write_text(json.dumps(dict(api_base=A, owner_token="secret")), encoding="utf-8")

    def replace(src, dst):
        raise PermissionError(13, "Permission denied", str(dst))

    monkeypatch.setattr(wiki_config.os, "replace", replace)
    wiki_config.load_wiki_config_on_startup()
    assert wiki_config.get_wiki_config() == {"api_base": A, "has_token": True}


# ---- wiki query -------------------------------------------------------------

class _Response:
    status = 200

    def __init__(self, text):
        self.text = text

    def read(self):
        return self.text.encode()

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


def _query(monkeypatch, replies):
    def urlopen(req, timeout=0):
        path = req.full_url[len(A):].split("?")[0]
        if path not in replies:
            raise OSError("no route")
        return _Response(replies[path])

    monkeypatch.setattr("harness.wiki._wiki_safe_urlopen", urlopen)
    return WikiClient(base_url=A, token="secret").query("why")


@pytest.mark.parametrize("empty", ['{"answer": ""}', '{"answer": " "}', "{}", "null", '""', ""])
def test_an_empty_answer_goes_to_the_next_endpoint(monkeypatch, empty):
    chat = json.dumps({"response": "yes"})
    assert _query(monkeypatch, {"/wiki/query": empty, "/wiki/chat": chat}) == "yes"
    search = json.dumps({"results": [{"title": "T", "slug": "t", "excerpt": "found"}]})
    assert "found" in _query(
        monkeypatch, {"/wiki/query": empty, "/wiki/chat": empty, "/wiki/search": search})


@pytest.mark.parametrize("text", ["plain answer", '["a"]'])
def test_an_answer_that_is_no_object_stays(monkeypatch, text):
    assert _query(monkeypatch, {"/wiki/query": text}) == text
