"""Characterization tests for workspace API peel (forget/get/symbols/workspaces)."""
from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from harness.api.workspace import (
    WorkspaceServices,
    get_workspace_symbols,
    get_workspaces,
    post_workspace_open,
    post_workspaces_create,
    post_workspaces_switch,
)


def _svc(cfg, tmp_path, *, forget_fn=None):
    home = tmp_path / "home"
    home.mkdir(exist_ok=True)
    ws_json = tmp_path / "workspace.json"
    cleared = {"n": 0}

    class _Ws:
        @staticmethod
        def switch_workspace(repo, name, allow_dirty=False):
            return {"switched": name, "allow_dirty": allow_dirty}

        @staticmethod
        def create_workspace(repo, name, branch=None):
            return {"created": name, "branch": branch}

        @staticmethod
        def list_workspaces(repo):
            return [{"name": "default", "repo": repo}]

    return WorkspaceServices(
        cfg=cfg,
        parse_bool=lambda v: bool(v) if not isinstance(v, str) else v.lower() in ("1", "true"),
        ws=_Ws,
        paths_same_workspace=lambda a, b: os_path_same(a, b),
        forget_recent_workspace=forget_fn or (lambda p: ["kept"]),
        clear_active_codegraph=lambda: cleared.__setitem__("n", cleared["n"] + 1),
        get_codegraph_status=lambda r: "ready" if r else "none",
        workspace_json_path=lambda: str(ws_json),
        home_workspace_path=lambda: str(home),
        prepare_home_workspace=lambda: str(home),
        is_app_install_root=lambda p: False,
        diag=lambda *a: None,
    ), cleared, ws_json, home


def os_path_same(a, b):
    import os
    try:
        return os.path.normcase(os.path.realpath(a)) == os.path.normcase(os.path.realpath(b))
    except Exception:
        return a == b



def test_workspaces_switch_create_list(tmp_path):
    cfg = SimpleNamespace(repo="/r")
    svc, _, _, _ = _svc(cfg, tmp_path)
    code, sw = post_workspaces_switch({"name": "a", "allow_dirty": True}, svc)
    assert code == 200 and sw["switched"] == "a" and sw["allow_dirty"] is True
    # The press was in another folder than the one that is open now.
    _, late = post_workspaces_switch({"name": "a", "allow_dirty": True, "repo": "/other"}, svc)
    assert late["ok"] is False and "switched" not in late
    code2, cr = post_workspaces_create({"name": "b", "branch": "main"}, svc)
    assert code2 == 200 and cr["created"] == "b"
    code3, listing = get_workspaces({}, svc)
    assert code3 == 200 and listing[0]["name"] == "default"



def test_workspace_symbols_query(monkeypatch, tmp_path):
    import sys
    import types

    repo = tmp_path / "proj"
    repo.mkdir()
    cfg = SimpleNamespace(repo=str(repo))
    svc, _, _, _ = _svc(cfg, tmp_path)

    pkg = types.ModuleType("puppetmaster")
    pkg.__path__ = []  # type: ignore[attr-defined]
    cg = types.ModuleType("puppetmaster.codegraph")

    def _query(search="", cwd=None, limit=20):
        return {
            "ok": True,
            "stdout": json.dumps([
                {
                    "node": {
                        "name": "Foo",
                        "kind": "class",
                        "filePath": "a.py",
                        "startLine": 3,
                    }
                }
            ]),
        }

    cg.codegraph_available = lambda: True  # type: ignore[attr-defined]
    cg.codegraph_ready = lambda r: True  # type: ignore[attr-defined]
    cg.codegraph_query = _query  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "puppetmaster", pkg)
    monkeypatch.setitem(sys.modules, "puppetmaster.codegraph", cg)

    code, empty = get_workspace_symbols("", svc)
    assert code == 200 and empty["status"] == "ready" and empty["symbols"] == []
    code2, hit = get_workspace_symbols("Foo", svc)
    assert code2 == 200 and hit["symbols"][0]["name"] == "Foo"



def _fresh_sessions():
    class _Sessions:
        active = None

        def list(self):
            return []

        def create(self, title="", repo="", branch=""):
            self.active = "s1"
            return {"id": "s1", "title": title}

        def switch(self, sid):
            self.active = sid

    return _Sessions()


def _bind_workspace_open(svc, sessions, tmp_path):
    attached = {"n": 0}
    cg_status = {"v": "none"}
    svc.sessions = sessions
    svc.save_active_transcript = lambda: None
    svc.note_boot_repo = lambda r: None
    svc.get_workspace_driver = lambda r: None
    svc.apply_model_context_window = lambda: None
    svc.record_recent_workspace = lambda r, as_active=True: []
    svc.sessions_state_dir = lambda: str(tmp_path)
    svc.session_belongs_to_workspace = lambda s, r, d: True
    svc.attach_view = lambda sid, defer_cold_build=False, view_repo=None: attached.__setitem__(
        "n", attached["n"] + 1
    )
    svc.puppetmaster_available = lambda: False
    svc.set_codegraph_status = lambda status, reason=None: cg_status.__setitem__(
        "v", status
    )
    svc.index_codegraph_bg = lambda r: None
    svc.maybe_refresh_codegraph = lambda r: None
    svc.get_codegraph_status = lambda r: cg_status["v"]
    return attached, cg_status



def test_workspace_open_archived_only_creates_blank_session(tmp_path):
    repo = tmp_path / "proj"
    repo.mkdir()
    cfg = SimpleNamespace(repo="", driver="m1")
    created = []

    class _Sessions:
        active = "s-archived"

        def list(self):
            return [
                {
                    "id": "s-archived",
                    "created": 9,
                    "repo": str(repo),
                    "archived": True,
                }
            ]

        def create(self, title="", repo="", branch=""):
            created.append({"title": title, "repo": repo})
            self.active = "s-new"
            return {"id": "s-new", "title": title}

        def switch(self, sid):
            raise AssertionError("must not switch to an archived session")

    sessions = _Sessions()
    svc, _, _, _ = _svc(cfg, tmp_path)
    _bind_workspace_open(svc, sessions, tmp_path)

    code, payload = post_workspace_open({"path": str(repo)}, svc)
    assert code == 200
    assert payload["created_session"] is True
    assert payload["active_session"] == "s-new"
    assert sessions.active == "s-new"
    assert created == [{"title": "proj", "repo": str(repo)}]



@pytest.mark.parametrize("newer_selection", [False, True])
def test_workspace_open_failed_attach_leaves_no_blank_or_recent(tmp_path, newer_selection):
    from harness.sessions import SessionStore
    prev, target, newer = (tmp_path / name for name in ("prev", "target", "newer"))
    for path in (prev, target, newer):
        path.mkdir()
    cfg = SimpleNamespace(repo=str(prev), driver="old-model")
    svc, _, _, _ = _svc(cfg, tmp_path)
    store = SessionStore(str(tmp_path / "sessions.json"))
    previous = store.create(repo=str(prev))["id"]
    other = store.create(repo=str(newer))["id"]
    store.switch(previous)
    svc.sessions = store
    svc.session_belongs_to_workspace = lambda s, r, d: s["repo"] == r
    recents = []
    svc.record_recent_workspace = lambda r: recents.append(r)
    class Full(Exception):
        pass
    def attach(*args, **kwargs):
        if newer_selection:
            cfg.repo = str(newer)
            store.switch(other)
        raise Full()
    svc.attach_view = attach
    svc.lease_exhausted_error = Full
    code, _ = post_workspace_open({"path": str(target)}, svc)
    assert code == 409
    assert len(store.list()) == 2
    assert recents == []
    assert store.active == (other if newer_selection else previous)
    assert cfg.repo == str(newer if newer_selection else prev)
