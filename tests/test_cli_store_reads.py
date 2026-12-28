from __future__ import annotations

import os

from harness.cli_job_merge import open_cli_durable_at


def test_a_second_look_at_the_jobs_writes_nothing(tmp_path):
    folder = str(tmp_path / "project")
    open_cli_durable_at(folder).store.init()
    file = tmp_path / "project" / "state.sqlite3"
    open_cli_durable_at(folder, busy_timeout_ms=400).list_jobs()
    os.utime(file, (1_000_000_000, 1_000_000_000))
    for _ in range(3):
        assert open_cli_durable_at(folder, busy_timeout_ms=400).list_jobs() == []
    assert file.stat().st_mtime == 1_000_000_000
    assert open_cli_durable_at(folder, busy_timeout_ms=700).store.busy_timeout_ms == 700
    assert open_cli_durable_at(folder, busy_timeout_ms=400).store.busy_timeout_ms == 400



def test_a_git_folder_that_git_refuses_is_asked_again(tmp_path, monkeypatch):
    from puppetmaster import state

    from harness.cli_job_merge import _durable_workspace_state_dir

    inner = tmp_path / "repo" / "inner"
    inner.mkdir(parents=True)
    (inner.parent / ".git").mkdir()
    monkeypatch.setattr(state, "_git_root", lambda cwd: None)
    assert _durable_workspace_state_dir(str(inner)) == state.project_state_dir_for(inner)
    monkeypatch.setattr(state, "_git_root", lambda cwd: inner.parent)
    assert _durable_workspace_state_dir(str(inner)) == state.project_state_dir_for(inner.parent)



def test_a_session_row_with_a_bad_folder_does_not_stop_the_start(tmp_path):
    import json

    from harness.sessions import SessionStore

    file = tmp_path / "harness_sessions.json"
    rows = [{"id": "a", "title": "one", "workspace_root": 7}, {"id": "b", "title": "two", "repo": ["x"]},
            {"id": "c", "title": "three", "workspace_root": None, "repo": str(tmp_path)}]
    file.write_text(json.dumps({"sessions": rows, "active": "a"}), encoding="utf-8")
    roots = {row["id"]: row["workspace_root"] for row in SessionStore(str(file)).list()}
    assert roots == {"a": "", "b": "", "c": str(tmp_path)}
