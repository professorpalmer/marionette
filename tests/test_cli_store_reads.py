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


def test_a_new_database_in_the_same_place_is_opened_again(tmp_path):
    folder, other = str(tmp_path / "project"), str(tmp_path / "other")
    for place in (folder, other):
        open_cli_durable_at(place).store.init()
    assert open_cli_durable_at(folder).list_jobs() == []
    job = open_cli_durable_at(other).store.create_job("the new one")
    for name in os.listdir(folder):
        if name.startswith("state.sqlite3"):
            os.remove(os.path.join(folder, name))
    os.replace(os.path.join(other, "state.sqlite3"), os.path.join(folder, "state.sqlite3"))
    assert [row["id"] for row in open_cli_durable_at(folder).list_jobs()] == [job.id]


def test_the_folder_of_a_project_is_asked_from_git_one_time(tmp_path, monkeypatch):
    import subprocess

    from puppetmaster import state

    from harness.cli_job_merge import _durable_workspace_state_dir

    monkeypatch.setenv("PUPPETMASTER_APP_STATE_ROOT", str(tmp_path / "app"))
    inner = tmp_path / "repo" / "inner"
    inner.mkdir(parents=True)
    asked = []
    real = state._git_root
    monkeypatch.setattr(state, "_git_root", lambda cwd: asked.append(cwd) or real(cwd))

    def look():
        got = _durable_workspace_state_dir(str(inner))
        assert got == state.default_state_dir(inner)
        asked.pop()
        return got

    seen = [look(), look()]
    subprocess.run(["git", "init", "-q", str(inner.parent)], check=True)
    seen += [look(), look()]
    subprocess.run(["git", "init", "-q", str(inner)], check=True)
    seen += [look(), look()]
    assert len(asked) == 3
    assert seen[0] == seen[1] == seen[4] == seen[5] != seen[2] == seen[3]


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


def test_the_store_of_the_app_stays_open(tmp_path):
    from types import SimpleNamespace

    from harness.conversation import ConversationalSession
    from harness.session import Session

    own = SimpleNamespace(state_dir=str(tmp_path / "state"))
    ConversationalSession.durable.fget(own).store.init()
    first = ConversationalSession.durable.fget(own)
    assert Session.state(own) is first is ConversationalSession.durable.fget(own)


def test_a_project_with_the_name_of_a_scratch_folder_has_its_store(tmp_path, monkeypatch):
    from harness.cli_job_merge import (
        _durable_workspace_state_dir, is_marionette_host_scratch_dir, mark_marionette_host_scratch,
        resolve_cli_state_dir)

    monkeypatch.setenv("PUPPETMASTER_APP_STATE_ROOT", str(tmp_path / "app"))
    monkeypatch.delenv("PUPPETMASTER_STATE_DIR", raising=False)
    project = tmp_path / "pmh-edit-tool"
    project.mkdir()
    store = _durable_workspace_state_dir(str(project))
    open_cli_durable_at(str(store)).store.init()
    assert resolve_cli_state_dir(str(project)) == str(store)
    assert is_marionette_host_scratch_dir(tmp_path / "pmh-edit-abc")
    mark_marionette_host_scratch(store)
    assert resolve_cli_state_dir(str(project)) is None
