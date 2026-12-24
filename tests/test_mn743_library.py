"""Faults of the refine cards, the second opinion, the wiki routes and the plugins."""
from __future__ import annotations

import json
import os
import secrets
import threading
from types import SimpleNamespace
from uuid import uuid4

import pytest

from harness import advisor_consult, plugin_registry, seal, wiki_config
from harness.advisor_consult import AdviceStore, AdvisorService
from harness.api import plugins as plugins_api
from harness.api import wiki as wiki_api
from harness.deferred_attach import DeferredPilotPlaceholder
from harness.harness_refine import HarnessRefineController
from harness.mcp_manager import McpManager
from harness.memory_store import MemoryStore
from harness.rule_store import Rule, RuleStore
from harness.skill_store import Skill, SkillStore
from harness.wiki import WikiClient
from tests.test_agent_plugins import _valid_package


@pytest.fixture(autouse=True)
def state(tmp_path, monkeypatch):
    root = tmp_path / "state"
    root.mkdir()
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.setenv("HARNESS_STATE_DIR", str(root))
    for name in ("WIKI_API_BASE", "WIKI_OWNER_TOKEN", "HARNESS_WIKI_URL", "HARNESS_WIKI_TOKEN"):
        # setenv first: monkeypatch then also removes what the code under test sets.
        monkeypatch.setenv(name, "")
    return root


# ---- refine -----------------------------------------------------------------

def _session(state, sid="session-A"):
    return SimpleNamespace(
        state_dir=str(state), harness_session_id=sid, _auto_mode=False,
        _frozen_system_prompt="FROZEN",
        _memory=MemoryStore(str(state / "memory.json")),
        _rules=RuleStore(str(state / "rules.json")),
        _skills=SkillStore(str(state / "skills")),
    )


def _accept(ctrl, **kwargs):
    prop = ctrl.propose(**kwargs)
    assert ctrl.accept(prop.id)["ok"]
    return prop.id


def test_rollback_takes_back_only_its_own_memory(state):
    session = _session(state)
    session._memory.add("for one folder", source="user", workspace="/work/a")
    before = session._memory._load()
    ctrl = HarnessRefineController(session)
    _accept(ctrl, kind="memory", text="from the card")
    later = session._memory.add("added in the settings", source="user")

    assert ctrl.rollback()["ok"]

    rows = session._memory._load()
    assert rows[:1] == before
    assert [r["id"] for r in rows[1:]] == [later.id]

    # A yes to a text that is there already adds nothing, so nothing goes.
    _accept(ctrl, kind="memory", text="For one folder")
    assert ctrl.rollback()["ok"]
    assert session._memory._load() == rows


def test_rollback_of_a_rule_keeps_later_rules_and_gives_the_old_one_back(state):
    session = _session(state)
    session._rules.add(Rule(text="Always test", state="active", source="manual"))
    ctrl = HarnessRefineController(session)
    _accept(ctrl, kind="rule", text="Always test")
    session._rules.add(Rule(text="Never guess", state="active"))
    assert ctrl.rollback()["ok"]
    assert {(r.text, r.state, r.source) for r in session._rules.list()} == {
        ("Always test", "active", "manual"), ("Never guess", "active", "")}


def test_rollback_takes_a_skill_back(state):
    session = _session(state)
    session._skills.save(Skill(name="Release", body="the old steps", state="active"))
    ctrl = HarnessRefineController(session)

    _accept(ctrl, kind="skill", text="x", name="Release", body="new steps")
    assert ctrl.rollback()["ok"]
    assert [(s.body, s.state) for s in session._skills.list()] == [("the old steps", "active")]

    _accept(ctrl, kind="skill", text="x", name="Another", body="steps")
    assert ctrl.rollback()["ok"]
    assert [s.name for s in session._skills.list()] == ["Release"]


@pytest.mark.parametrize("scope,kind", [("local", "memory"), ("global", "role")])
def test_rollback_of_a_local_entry_keeps_the_others(state, scope, kind):
    ctrl = HarnessRefineController(_session(state))
    _accept(ctrl, kind=kind, text="mine", scope=scope)
    ctrl.local.add(kind, {"id": "other", "text": "of another session"})
    assert ctrl.rollback()["ok"]
    assert [e["id"] for e in ctrl.local.list(kind)] == ["other"]


def test_a_no_to_another_id_changes_nothing(state):
    session = _session(state)
    ctrl = HarnessRefineController(session)
    first = _accept(ctrl, kind="memory", text="one")
    second = _accept(ctrl, kind="memory", text="two")
    assert not ctrl.dismiss("nothing")["ok"]
    assert not ctrl.dismiss(first)["ok"]
    assert len(session._memory.list()) == 2
    assert ctrl.dismiss(second) == {"ok": True, "rolled_back": True}
    assert [e.text for e in session._memory.list()] == ["one"]


def test_a_rollback_is_used_up_and_belongs_to_its_session(state):
    session = _session(state)
    prop_id = _accept(HarnessRefineController(session), kind="rule", text="Prefer tabs")

    other = HarnessRefineController(_session(state, "session-B"))
    assert not other.rollback()["ok"]
    assert len(session._rules.list()) == 1

    # After a new start the record comes from the disk.
    again = HarnessRefineController(session)
    assert again.dismiss(prop_id)["ok"]
    assert session._rules.list() == []
    session._rules.add(Rule(text="Prefer tabs", state="active"))
    assert not again.rollback()["ok"]
    assert len(session._rules.list()) == 1


def test_a_yes_that_cannot_save_still_waits(state, monkeypatch):
    session = _session(state)
    ctrl = HarnessRefineController(session)
    prop = ctrl.propose(kind="memory", text="keep me")

    def full(entries):
        raise OSError("disk full")

    with monkeypatch.context() as patch:
        patch.setattr(session._memory, "_save", full)
        assert ctrl.accept(prop.id) == {"ok": False, "error": "disk full"}
    assert ctrl.accept(prop.id)["ok"]
    assert [e.text for e in session._memory.list()] == ["keep me"]


# ---- second opinion ---------------------------------------------------------

def _receipt(**fields):
    return {"request_id": str(uuid4()), "question": "q", "status": "running",
            "session_id": "session-A", "answer": "", "owner_pid": os.getpid(), **fields}


def test_an_answer_after_the_cancel_is_not_kept(state):
    store = AdviceStore(str(state), "session-A")
    receipt, _ = store.create(_receipt())
    store.update(receipt["request_id"], status="cancelling")
    store.update(receipt["request_id"], status="succeeded", answer="too late")
    row = store.get(receipt["request_id"])
    assert (row["status"], row["answer"]) == ("cancelled", "")


def test_a_receipt_ends_when_another_process_has_the_old_number(state, monkeypatch):
    service = AdvisorService(str(state))
    store = AdviceStore(str(state), "session-A")
    monkeypatch.setattr("harness.local_model_manager.read_process_start_key", lambda pid: "now")
    old, _ = store.create(_receipt(owner_started="before the crash"))
    live, _ = store.create(_receipt(owner_started="now"))
    status = {r["request_id"]: r["status"] for r in service.history("session-A")}
    assert status == {old["request_id"]: "interrupted", live["request_id"]: "running"}


class _Driver:
    timeout = 45

    def chat(self, messages, **kwargs):
        return SimpleNamespace(text="CNRYanswer", error="", tokens_in=1, tokens_out=1,
                               model="cheap", meta={})


def _consult(state, sid):
    service = AdvisorService(str(state), resolver=lambda spec: ("cheap/mini", _Driver()))
    service.start(sid, str(uuid4()), "CNRYquestion", [{"role": "user", "content": "CNRYchat"}], "x")
    for thread in threading.enumerate():
        if thread.name.startswith("advisor-"):
            thread.join(20)
    return service.history(sid)[0]


def test_a_new_receipt_names_the_start_of_its_process(state, monkeypatch):
    monkeypatch.setattr("harness.local_model_manager.read_process_start_key", lambda pid: "now")
    row = _consult(state, "session-A")
    assert (row["status"], row["owner_started"]) == ("succeeded", "now")


@pytest.fixture
def sealed_sid(state):
    seal.lock()
    seal._sealed_ids.clear()
    master = secrets.token_bytes(32)
    os.makedirs(seal.seal_dir(), exist_ok=True)
    with open(seal.config_path(), "w", encoding="utf-8") as fh:
        json.dump({"v": 1, "enabled": True, "key_id": seal.key_id(master).hex()}, fh)
    seal.unlock(master)
    seal.create_session("sealedsid")
    yield "sealedsid"
    seal.lock()
    seal._sealed_ids.clear()


def test_the_receipt_of_an_encrypted_session_is_encrypted(state, sealed_sid):
    row = _consult(state, sealed_sid)
    assert (row["status"], row["answer"]) == ("succeeded", "CNRYanswer")
    assert "CNRYchat" in row["snapshot"]
    for path in (state / "session_advice").iterdir():
        assert b"CNRY" not in path.read_bytes()


# ---- wiki -------------------------------------------------------------------

BASE = "http://127.0.0.1:9"


def _write_fails(monkeypatch):
    def replace(src, dst):
        raise PermissionError(13, "Permission denied", str(dst))

    monkeypatch.setattr(wiki_config.os, "replace", replace)


def test_a_disconnect_that_fails_says_so(state, monkeypatch):
    wiki_config.set_wiki_config(api_base=BASE, owner_token="tok")
    with monkeypatch.context() as patch:
        _write_fails(patch)
        status, body = wiki_api.post_wiki_disconnect()
    assert status == 500
    assert body["error"] and body["has_token"] is True
    assert os.environ["WIKI_OWNER_TOKEN"] == "tok"
    assert wiki_api.post_wiki_disconnect() == (200, {"api_base": "", "has_token": False})


def test_a_token_that_was_not_removed_is_not_reported_as_removed(state, monkeypatch):
    wiki_config.set_wiki_config(api_base=BASE, owner_token="tok")
    with monkeypatch.context() as patch:
        _write_fails(patch)
        status, body = wiki_api.post_wiki_config({"owner_token": ""})
    assert status == 500
    assert body["error"] and body["has_token"] is True


@pytest.mark.parametrize("token", ["secretpart\nX: y", "secretpartł"])
def test_no_error_shows_the_wiki_token(monkeypatch, token):
    wiki_api.clear_wiki_graph_cache()
    monkeypatch.setenv("WIKI_API_BASE", BASE)
    monkeypatch.setenv("WIKI_OWNER_TOKEN", token)
    # The header fails before a connection; without a server nothing else can answer.
    monkeypatch.setattr("http.client.HTTPConnection.connect", lambda self: None)
    client = WikiClient(timeout=2)
    _status, payload = wiki_api.get_wiki_graph(
        wiki_api.WikiServices(cfg=SimpleNamespace(wiki_url=""), get_pilot=lambda: None))
    result = client.ingest("slug", "text")
    texts = [payload["error"], result.error, client.query("what"), client.graph()["error"]]
    for text in texts:
        assert "secretpart" not in text
        assert "wiki token" in text
    assert result.ok is False


def test_prepared_pages_wait_for_the_session_that_is_built():
    placeholder = DeferredPilotPlaceholder(session_id="s", state_dir="")
    svc = wiki_api.WikiServices(cfg=None, get_pilot=lambda: placeholder)
    pages = [{"title": "t", "body": "b"}]
    placeholder.mark_ready(SimpleNamespace(ingest_prepared_pages=len))
    assert wiki_api.post_wiki_ingest_prepared({"pages": pages}, svc) == (
        200, {"ok": True, "ingested": 1})

    placeholder = DeferredPilotPlaceholder(session_id="s", state_dir="")
    placeholder.mark_failed(OSError("no build"))
    status, body = wiki_api.post_wiki_ingest_prepared({"pages": pages}, svc)
    assert (status, body["ok"], body["code"]) == (409, False, "pilot_not_ready")


# ---- plugins ----------------------------------------------------------------

class _Client:
    alive = True

    def __init__(self):
        self.stopped = False

    def stop(self):
        self.stopped = True


@pytest.fixture
def plugin(tmp_path):
    record = plugin_registry.install_from_source(str(_valid_package(tmp_path / "source")))
    return plugin_registry.enable_plugin(record.id)


@pytest.fixture
def running(tmp_path, plugin):
    """The services with one server of the plugin and one of the user."""
    mcp = McpManager(config_path=str(tmp_path / "mcp.json"))
    mcp._clients[f"{plugin.namespace}__worker"] = _Client()
    mcp._clients["mine"] = _Client()
    return plugins_api.PluginServices(mcp=mcp)


def test_an_id_cannot_leave_the_plugins_folder(tmp_path, state):
    outside = _valid_package(tmp_path / "x")
    plugin_registry.write_integrity_stamp(outside)
    (state / "plugins").mkdir()
    for plugin_id in ("../../x", str(outside), "..", "."):
        status, body = plugins_api.post_plugins_enable(
            {"id": plugin_id}, plugins_api.PluginServices())
        assert (status, body["error"]) == (400, f"plugin not found: {plugin_id}")

    # An older version could save such an id: it gives nothing, and "off" removes it.
    plugin_registry._write_enabled(["../../x"])
    assert plugin_registry.list_enabled_plugin_skills() == []
    assert plugin_registry.list_enabled_mcp_servers() == {}
    status, body = plugins_api.post_plugins_disable(
        {"id": "../../x"}, plugins_api.PluginServices())
    assert (status, body["plugin"]["error"]) == (200, "plugin not found")
    assert plugin_registry._read_enabled() == []


def test_disable_stops_a_server_of_changed_files(state, plugin, running):
    skill = state / "plugins" / plugin.id / "skills" / "summarize" / "SKILL.md"
    skill.write_text(skill.read_text(encoding="utf-8") + "changed\n", encoding="utf-8")
    assert plugins_api.post_plugins_disable({"id": plugin.id}, running)[0] == 200
    assert list(running.mcp._clients) == ["mine"]


def test_a_forced_install_stops_the_old_server(tmp_path, plugin, running):
    old = running.mcp._clients[f"{plugin.namespace}__worker"]
    (tmp_path / "source" / "mcp.json").unlink()
    status, body = plugins_api.post_plugins_install(
        {"path": str(tmp_path / "source"), "force": True}, running)
    assert (status, body["plugin"]["enabled"]) == (200, False)
    assert old.stopped
    assert list(running.mcp._clients) == ["mine"]


def test_disable_with_an_unknown_capability_is_no_error(state, plugin, running):
    path = state / "plugins" / plugin.id / "plugin.json"
    manifest = json.loads(path.read_text(encoding="utf-8"))
    manifest["extensions"] = {"marionette": {"requested_capabilities": ["root"]}}
    path.write_text(json.dumps(manifest), encoding="utf-8")
    status, body = plugins_api.post_plugins_disable({"id": plugin.id}, running)
    assert (status, body["ok"], body["plugin"]["enabled"]) == (200, True, False)
    assert "unknown capability" in body["plugin"]["error"]
