from __future__ import annotations

"""Faults of jobs, scratch notes and nested sessions that the port comparison found."""

import threading
from types import SimpleNamespace

import pytest

from harness.job_cancel import drain_job_ids_dual_store
from harness.session_scratch import SessionScratchStore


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



# -- children at the start of the app ----------------------------------------
