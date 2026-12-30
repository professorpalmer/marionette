"""Home workspace, session relocate, and cross-workspace session bank."""
import os

import pytest

import harness.server as srv
from harness.sessions import SessionStore



def test_migrate_empty_roots_to_home(tmp_path):
    store = SessionStore(str(tmp_path / "harness_sessions.json"))
    orphan = store.create("Orphan", repo="", workspace_root="")
    rooted = store.create("Rooted", repo=str(tmp_path / "p"), workspace_root=str(tmp_path / "p"))
    home = str(tmp_path / "home")
    os.makedirs(home, exist_ok=True)
    moved = store.migrate_empty_roots(home)
    assert orphan["id"] in moved
    assert rooted["id"] not in moved
    rows = {r["id"]: r for r in store.rows()}
    assert rows[orphan["id"]]["workspace_root"] == home
    assert rows[rooted["id"]]["workspace_root"] == str(tmp_path / "p")



def test_list_bank_chrono_and_query(tmp_path):
    store = SessionStore(str(tmp_path / "harness_sessions.json"))
    a = store.create("Alpha", repo="/a", workspace_root="/a")
    b = store.create("Beta searchme", repo="/b", workspace_root="/b")
    # Force created ordering on the live store rows (rows() returns copies).
    with store._lock:
        for s in store._sessions:
            if s["id"] == a["id"]:
                s["created"] = 100.0
            if s["id"] == b["id"]:
                s["created"] = 200.0
        store._save()

    bank = store.list_bank(limit=10)
    assert bank[0]["id"] == b["id"]
    filtered = store.list_bank(query="searchme")
    assert len(filtered) == 1
    assert filtered[0]["id"] == b["id"]
    # The limit cuts by last use: the old chat was used after the new one.
    (tmp_path / "transcripts").mkdir(exist_ok=True)
    (tmp_path / "transcripts" / f"{a['id']}.json").write_text("{}", encoding="utf-8")
    assert [r["id"] for r in store.list_bank(limit=1, state_dir=str(tmp_path))] == [a["id"]]



@pytest.mark.parametrize("relative", [False, True])
def test_handle_session_relocate_api(monkeypatch, tmp_path, relative):
    home = tmp_path / "home"
    proj = home / "target"
    proj.mkdir(parents=True)

    # Isolate session store
    store = SessionStore(str(tmp_path / "harness_sessions.json"))
    meta = store.create("Stay", repo=str(home), workspace_root=str(home))
    monkeypatch.setattr(srv, "_sessions", store)
    monkeypatch.setattr(srv, "_save_active_transcript", lambda: None)
    monkeypatch.setattr(srv, "_attach_view", lambda *a, **k: None)
    monkeypatch.setattr(srv, "_record_recent_workspace", lambda *a, **k: [str(proj)])
    monkeypatch.setattr(srv, "_note_boot_repo", lambda *a, **k: None)
    monkeypatch.setattr(srv, "_index_codegraph_bg", lambda *a, **k: None)
    monkeypatch.setattr(srv, "_maybe_refresh_codegraph", lambda *a, **k: None)
    monkeypatch.setattr(srv, "_puppetmaster_available", lambda: True)
    monkeypatch.setattr(srv, "_get_codegraph_status", lambda *a, **k: "indexing")
    monkeypatch.setattr(srv, "_is_app_install_root", lambda *a, **k: False)
    srv._cfg.repo = str(home)

    status, payload = srv._handle_session_relocate({
        "session_id": meta["id"],
        # A relative name starts at the open project, not at the folder of the program.
        "workspace_root": "target" if relative else str(proj),
        "title": "In project",
    })
    assert status == 200
    assert payload["ok"] is True
    assert payload["active"] == meta["id"]
    assert payload["repo"] == str(proj)
    row = next(r for r in store.rows() if r["id"] == meta["id"])
    assert row["workspace_root"] == str(proj)
    assert row["title"] == "In project"
    assert srv._cfg.repo == str(proj)
