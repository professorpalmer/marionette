from __future__ import annotations

"""Faults of jobs, scratch notes and nested sessions that the port comparison found."""

import os
import threading
from types import SimpleNamespace

import pytest

from harness import nested_sessions as ns
from harness import session_scratch
from harness.job_cancel import cancel_job_dual_store, drain_job_ids_dual_store
from harness.session_scratch import SCRATCH_FILENAME, SessionScratchStore
from harness.sessions import SessionStore


# -- cancel of a job that is over --------------------------------------------


@pytest.fixture
def job_stores(tmp_path, monkeypatch):
    from puppetmaster.store_factory import create_store

    session = create_store("sqlite", tmp_path / "session")
    cli = create_store("sqlite", tmp_path / "cli")
    monkeypatch.setattr("harness.cli_job_merge.open_cli_durable_state",
                        lambda _repo="": SimpleNamespace(store=cli))
    return {"session": session, "cli": cli}


def _job(store, status):
    job = store.create_job("goal")
    store.update_job_status(job.id, status)
    return store.get_job(job.id)


@pytest.mark.parametrize("where", ["session", "cli"])
@pytest.mark.parametrize("status", ["complete", "failed", "cancelled"])
def test_cancel_keeps_the_end_of_a_job(job_stores, where, status):
    from puppetmaster.models import JobStatus

    before = _job(job_stores[where], JobStatus(status))
    result = cancel_job_dual_store(before.id, harness_store=job_stores["session"])
    assert result == {"ok": False, "job_id": before.id, "durable": True,
                      "marked": False, "status": status}
    assert job_stores[where].get_job(before.id) == before


def test_stop_cancels_only_the_jobs_that_still_run(job_stores):
    from puppetmaster.models import JobStatus

    store = job_stores["session"]
    done = _job(store, JobStatus.COMPLETE)
    running = _job(store, JobStatus.RUNNING)
    stalled = _job(store, JobStatus.STALLED)
    assert drain_job_ids_dual_store([done.id, running.id, stalled.id],
                                    harness_store=store) == [running.id, stalled.id]
    assert store.get_job(done.id) == done
    assert store.get_job(running.id).status == JobStatus.CANCELLED


def test_cancel_of_a_running_job_works(job_stores):
    from puppetmaster.models import JobStatus

    job = _job(job_stores["cli"], JobStatus.RUNNING)
    result = cancel_job_dual_store(job.id, harness_store=job_stores["session"])
    assert result == {"ok": True, "job_id": job.id, "durable": True, "marked": True}
    assert job_stores["cli"].get_job(job.id).status == JobStatus.CANCELLED


# -- scratch notes -----------------------------------------------------------


def test_two_sessions_that_store_at_one_moment_keep_both_notes(tmp_path, monkeypatch):
    first, second = SessionScratchStore(str(tmp_path)), SessionScratchStore(str(tmp_path))
    loaded, go_on = threading.Event(), threading.Event()
    real_load = SessionScratchStore._load_raw

    def slow_load(self):
        data = real_load(self)
        if self is first:
            loaded.set()
            go_on.wait(5)
        return data

    monkeypatch.setattr(SessionScratchStore, "_load_raw", slow_load)
    one = threading.Thread(target=first.set, args=("a", "1"))
    two = threading.Thread(target=second.set, args=("b", "2"))
    one.start()
    assert loaded.wait(5)
    two.start()
    # Without a lock the second note is on the disk now, and the first set drops it.
    two.join(0.3)
    go_on.set()
    one.join(5)
    two.join(5)
    assert SessionScratchStore(str(tmp_path)).list() == [("a", 1), ("b", 1)]


def test_two_damaged_files_in_one_second_are_both_kept(tmp_path, monkeypatch):
    monkeypatch.setattr(session_scratch, "time", SimpleNamespace(time=lambda: 1000.0))
    store = SessionScratchStore(str(tmp_path))
    kept = []
    for text in ("{one", "{two"):
        (tmp_path / SCRATCH_FILENAME).write_text(text, encoding="utf-8")
        store.clear()
        kept.append(store.last_quarantine_path)
    assert [open(path, encoding="utf-8").read() for path in kept] == ["{one", "{two"]


# -- children at the start of the app ----------------------------------------


class _App:
    """A supervisor over a real session file. ``status`` is what the runners do."""

    def __init__(self, tmp_path) -> None:
        self.store = SessionStore(os.path.join(str(tmp_path), "sessions.json"))
        self.status: dict = {}
        self.turns: list = []
        self.on_worktree = lambda: None
        self.sup = ns.NestedSupervisor(ns.NestServices(
            sessions=self.store,
            get_runner=lambda sid: None,
            runner_status=lambda sid: self.status.get(sid, "missing"),
            run_turn=lambda sid, message, **_kw: self.turns.append((sid, message)),
            persist=lambda sid, runner: None,
            diag=lambda *a, **k: None,
            add_worktree=self._add_worktree,
        ))

    def _add_worktree(self, repo, branch):
        self.on_worktree()
        return {"path": os.path.join(repo, branch), "branch": branch}

    def parent(self):
        row = self.store.create("Parent", repo="/work/proj", workspace_root="/work/proj")
        return SimpleNamespace(harness_session_id=row["id"], _history=[])


def _cut_child(tmp_path):
    """A new app over the file of an app that ended while a child worked."""
    old = _App(tmp_path)
    parent = old.parent()
    child = old.sup.start(parent, name="kid", brief="long task")["session_id"]
    return _App(tmp_path), parent, child


def test_boot_pass_leaves_a_child_that_works_alone(tmp_path):
    app = _App(tmp_path)
    parent = app.parent()
    child = app.sup.start(parent, name="kid", brief="long task")["session_id"]
    assert app.sup.reconcile_on_boot() == []
    assert [sid for sid, _message in app.turns] == [child]
    assert "boot_resumes" not in app.store.nest_of(child)


def test_boot_pass_leaves_a_child_whose_worktree_is_not_ready_alone(tmp_path):
    app = _App(tmp_path)
    parent = app.parent()
    app.on_worktree = app.sup.reconcile_on_boot
    app.sup.start(parent, name="kid", brief="long task")
    assert [message.endswith("long task") for _sid, message in app.turns] == [True]


def test_boot_pass_leaves_a_child_that_the_user_drives_alone(tmp_path):
    app, _parent, child = _cut_child(tmp_path)
    app.status[child] = "running"
    assert app.sup.reconcile_on_boot() == [] and app.turns == []


def test_boot_pass_still_resumes_a_child_that_the_restart_cut(tmp_path):
    app, _parent, child = _cut_child(tmp_path)
    # A runner that is only built for a view runs no turn.
    app.status[child] = "attaching"
    assert app.sup.reconcile_on_boot() == [child]
    assert app.store.nest_of(child)["boot_resumes"] == 1
    assert "restarted" in app.turns[0][1]


def test_a_message_and_the_boot_pass_start_one_turn(tmp_path, monkeypatch):
    app, parent, child = _cut_child(tmp_path)
    real_begin = app.sup._begin
    passes = []

    def slow_begin(sid, message, **kw):
        if not passes:
            boot = threading.Thread(target=app.sup.reconcile_on_boot)
            passes.append(boot)
            boot.start()
            # Without the lock around the check, the boot pass begins a turn here.
            boot.join(0.3)
        real_begin(sid, message, **kw)

    monkeypatch.setattr(app.sup, "_begin", slow_begin)
    assert app.sup.message(parent, child, "go on")["ok"]
    passes[0].join(5)
    assert app.turns == [(child, "go on")]
