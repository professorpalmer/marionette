"""Workspace-scoped session listing, legacy inference, delete, and clear."""
from __future__ import annotations

import json
import subprocess
import threading
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer

import pytest

from harness.sessions import (
    SessionStore,
    infer_legacy_session_root,
    save_transcript,
    session_visible_for_workspace,
)


def _server():
    import harness.server as srv
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), srv.Handler)
    port = httpd.server_address[1]
    t = threading.Thread(target=httpd.serve_forever, daemon=True)
    t.start()
    return httpd, port, srv


def _get(port, path, headers=None):
    h = dict(headers or {})
    if "X-Harness-Token" not in h:
        import harness.server as _srv
        h["X-Harness-Token"] = _srv._TOKEN
    req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", headers=h, method="GET")
    return urllib.request.urlopen(req, timeout=10)


def _post(port, path, body, headers):
    req = urllib.request.Request(
        f"http://127.0.0.1:{port}{path}",
        data=json.dumps(body).encode(),
        headers=headers,
        method="POST",
    )
    return urllib.request.urlopen(req, timeout=10)



def _setup_server(tmp_path, srv):
    srv._cfg.state_dir = str(tmp_path)
    srv._sessions.path = str(tmp_path / "harness_sessions.json")
    srv._sessions._sessions = []
    srv._sessions._active = None


def test_sessions_filtered_by_workspace_two_roots(tmp_path):
    httpd, port, srv = _server()
    repo_a = tmp_path / "repo_a"
    repo_b = tmp_path / "repo_b"
    repo_a.mkdir()
    repo_b.mkdir()
    _setup_server(tmp_path, srv)

    try:
        meta_a = srv._sessions.create("A", repo=str(repo_a), workspace_root=str(repo_a))
        meta_b = srv._sessions.create("B", repo=str(repo_b), workspace_root=str(repo_b))

        srv._cfg.repo = str(repo_a)
        resp_a = _get(port, "/api/sessions")
        sessions_a = json.loads(resp_a.read().decode())
        assert {s["id"] for s in sessions_a} == {meta_a["id"]}

        srv._cfg.repo = str(repo_b)
        resp_b = _get(port, "/api/sessions")
        sessions_b = json.loads(resp_b.read().decode())
        assert {s["id"] for s in sessions_b} == {meta_b["id"]}
    finally:
        httpd.shutdown()


def _alias_or_symlink_root(tmp_path):
    repo = tmp_path / "marionette"
    repo.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    alias = tmp_path / "Marionette"
    if not alias.exists():
        alias.symlink_to(repo, target_is_directory=True)
    return repo, alias



def test_sessions_api_lists_nested_alias_under_canonical_workspace(tmp_path):
    httpd, port, srv = _server()
    repo, alias = _alias_or_symlink_root(tmp_path)
    nested = alias / "nested" / "child"
    nested.mkdir(parents=True)
    missing = alias / "nested" / "historical-gone"
    other = tmp_path / "other-root"
    other.mkdir()
    _setup_server(tmp_path, srv)

    try:
        nested_session = srv._sessions.create(
            "Nested alias",
            repo=str(nested),
            workspace_root=str(nested),
        )
        missing_session = srv._sessions.create(
            "Historical nested",
            repo=str(missing),
            workspace_root=str(missing),
        )
        foreign = srv._sessions.create(
            "Other root",
            repo=str(other),
            workspace_root=str(other),
        )
        srv._cfg.repo = str(repo)

        sessions = json.loads(_get(port, "/api/sessions").read().decode())
        ids = {session["id"] for session in sessions}
        assert nested_session["id"] in ids
        assert missing_session["id"] in ids
        assert foreign["id"] not in ids

        assert session_visible_for_workspace(nested_session, str(repo), str(tmp_path))
        assert session_visible_for_workspace(missing_session, str(repo), str(tmp_path))
        assert not session_visible_for_workspace(nested_session, str(other), str(tmp_path))
    finally:
        httpd.shutdown()



def test_legacy_session_without_stored_root_uses_transcript_cwd(tmp_path):
    store = SessionStore(str(tmp_path / "sessions.json"))
    repo_a = tmp_path / "repo_a"
    repo_b = tmp_path / "repo_b"
    repo_a.mkdir()
    repo_b.mkdir()

    legacy = {"id": "legacy1", "title": "Legacy", "created": 1.0}
    store._sessions.append(legacy)
    save_transcript(
        str(tmp_path),
        "legacy1",
        {
            "history": [],
            "display": [{"type": "card", "id": "a1", "cwd": str(repo_a)}],
        },
    )

    assert session_visible_for_workspace(legacy, str(repo_a), str(tmp_path))
    assert not session_visible_for_workspace(legacy, str(repo_b), str(tmp_path))
    assert infer_legacy_session_root(legacy, str(tmp_path)) == str(repo_a)



def test_delete_active_session_stays_in_same_workspace(tmp_path):
    """Deleting the active session must not promote any other transcript.

    The client opens a blank session in the same workspace. Promoting a sibling
    (or the newest global session) auto-switched dirs and leaked other chats.
    """
    store = SessionStore(str(tmp_path / "sessions.json"))
    repo_a = tmp_path / "repo_a"
    repo_b = tmp_path / "repo_b"
    repo_a.mkdir()
    repo_b.mkdir()

    older_a = store.create("A-old", repo=str(repo_a), workspace_root=str(repo_a))
    newest_b = store.create("B-new", repo=str(repo_b), workspace_root=str(repo_b))
    active_a = store.create("A-active", repo=str(repo_a), workspace_root=str(repo_a))

    new_active = store.delete(active_a["id"])
    assert new_active is None
    assert store.active is None
    remaining = {row["id"] for row in store.rows()}
    assert older_a["id"] in remaining
    assert newest_b["id"] in remaining
    assert active_a["id"] not in remaining



def test_ephemeral_temp_sessions_pruned_on_load(tmp_path, monkeypatch):
    """Session rows rooted in the OS temp dir (worker worktrees, test repos
    that leaked into live state) are dropped when the store loads."""
    import harness.sessions as sessions_mod

    fake_tmp = tmp_path / "faketmp"
    temp_repo = fake_tmp / "tmpabc123"
    temp_repo.mkdir(parents=True)
    real_repo = tmp_path / "repo_a"
    real_repo.mkdir()

    path = tmp_path / "sessions.json"
    path.write_text(json.dumps({
        "sessions": [
            {"id": "real1", "title": "Real", "created": 1.0,
             "workspace_root": str(real_repo)},
            {"id": "temp1", "title": "tmpabc123", "created": 2.0,
             "workspace_root": str(temp_repo)},
        ],
        "active": "real1",
    }))

    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
    monkeypatch.setattr(sessions_mod.tempfile, "gettempdir", lambda: str(fake_tmp))
    store = SessionStore(str(path))

    ids = {s["id"] for s in store._sessions}
    assert ids == {"real1"}



@pytest.mark.parametrize("newest", ["above", "below"])
def test_open_folder_never_picks_a_session_of_a_folder_above_or_below(tmp_path, newest):
    """Home holds each project folder. To open "home/rea" picked the newest session
    of "home", and the switch to it added "home" to the project list."""
    httpd, port, srv = _server()
    above = tmp_path / "home"
    opened = above / "rea"
    below = opened / "tools"
    below.mkdir(parents=True)
    _setup_server(tmp_path, srv)
    other = {"above": above, "below": below}[newest]

    try:
        own = srv._sessions.create("Own", repo=str(opened), workspace_root=str(opened))
        srv._sessions._sessions[-1]["created"] = 1.0
        srv._sessions.create("Newer", repo=str(other), workspace_root=str(other))

        resp = _post(
            port,
            "/api/workspace/open",
            {"path": str(opened)},
            {"Content-Type": "application/json", "X-Harness-Token": srv._TOKEN},
        )
        data = json.loads(resp.read().decode())
        assert data["active_session"] == own["id"]
        assert data["created_session"] is False
    finally:
        httpd.shutdown()


def test_clear_sessions_keeps_folders_above_and_below(tmp_path):
    store = SessionStore(str(tmp_path / "sessions.json"))
    above = tmp_path / "home"
    cleared = above / "rea"
    below = cleared / "tools"
    below.mkdir(parents=True)
    ids = {
        name: store.create(name, repo=str(root), workspace_root=str(root))["id"]
        for name, root in {"above": above, "cleared": cleared, "below": below}.items()
    }

    deleted, _ = store.clear_for_workspace(str(cleared), str(tmp_path))

    assert deleted == [ids["cleared"]]
    assert {s["id"] for s in store.list()} == {ids["above"], ids["below"]}
