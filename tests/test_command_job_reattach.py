"""Wave 4: command-job launch checkpoints, restart recovery, and reattach.

Covers launch-before-process ordering, exactly-one terminal receipt (first
wins), late/duplicate callbacks, restart rehydration from durable facts, and
stream-checkpoint helpers. SSE/renderer loss must never reopen a terminal
child or discard completed siblings.
"""
from __future__ import annotations

import os
import threading
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from harness.command_jobs import (
    command_job_recovery_state,
)
from harness.local_jobs import LocalJobsMixin


class _Session(LocalJobsMixin):
    """Minimal LocalJobsMixin host (no ConversationalSession)."""

    def __init__(self, state_dir, repo, session_id="sess-reattach"):
        self._local_jobs = {}
        self._local_jobs_lock = threading.RLock()
        self._local_job_cancels = {}
        self._local_jobs_path = os.path.join(state_dir, "swarm_local_jobs.json")
        self.harness_session_id = session_id
        self._state_dir_or_tempdir = state_dir
        self.state_dir = state_dir
        self.config = SimpleNamespace(repo=repo, driver="stub-oracle-v2")
        self._auto_mode = False
        self._auto_command_guard = False
        self._cancel = None
        self._append_action_result = MagicMock()


@pytest.fixture
def session(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    return _Session(str(tmp_path), str(repo)), str(tmp_path), str(repo)



def test_finish_is_idempotent_first_terminal_wins(session):
    sess, state_dir, repo = session
    sess._register_command_job(
        "local-cmd-once",
        command="echo once",
        action_id="a-once",
        cwd=repo,
    )
    assert sess._checkpoint_command_job_launch("local-cmd-once") is True
    first = sess._finish_command_job(
        "local-cmd-once",
        status="completed",
        summary="exit 0 · first",
        exit_code=0,
        output="first\n",
    )
    second = sess._finish_command_job(
        "local-cmd-once",
        status="failed",
        summary="late overwrite",
        exit_code=99,
        output="late\n",
    )
    assert first is True
    assert second is False
    job = sess.get_local_job("local-cmd-once")
    assert job["status"] == "completed"
    assert job["terminal_receipt"]["status"] == "completed"
    assert job["terminal_receipt"]["summary"] == "exit 0 · first"
    assert job["exit_code"] == 0
    assert job["output"] == "first\n"



def test_restart_preserves_terminal_and_heals_unfinished(session):
    sess, state_dir, repo = session
    # Completed child — must survive restart unchanged.
    sess._register_command_job(
        "local-cmd-done",
        command="echo done",
        action_id="a-done",
        cwd=repo,
    )
    sess._checkpoint_command_job_launch("local-cmd-done")
    sess._finish_command_job(
        "local-cmd-done",
        status="completed",
        summary="exit 0 · done",
        exit_code=0,
        output="done\n",
    )
    # Registered never launched — honest cancelled, not rerun.
    sess._register_command_job(
        "local-cmd-unlaunched",
        command="sleep 999",
        action_id="a-un",
        cwd=repo,
    )
    # Launch-checkpointed but still running when process dies.
    sess._register_command_job(
        "local-cmd-inflight",
        command="sleep 1",
        action_id="a-in",
        cwd=repo,
    )
    sess._checkpoint_command_job_launch("local-cmd-inflight")
    sess._mark_command_job_running("local-cmd-inflight")
    sess._persist_local_jobs()

    restarted = _Session(state_dir, repo, session_id="sess-reattach")
    restarted._load_local_jobs()

    done = restarted.get_local_job("local-cmd-done")
    assert done["status"] == "completed"
    assert done["terminal_receipt"]["status"] == "completed"
    assert done["terminal_receipt"]["summary"] == "exit 0 · done"
    assert command_job_recovery_state(done) == "terminal"

    unlaunched = restarted.get_local_job("local-cmd-unlaunched")
    assert unlaunched["status"] == "cancelled"
    assert "before launch" in unlaunched["terminal_receipt"]["summary"].lower()
    assert unlaunched["terminal_receipt"].get("had_launch_checkpoint") is False

    inflight = restarted.get_local_job("local-cmd-inflight")
    assert inflight["status"] == "unknown"
    assert inflight["terminal_receipt"] is None
    assert inflight["recovery_receipt"]["recovery"] == "outcome_unknown_after_restart"
    assert inflight["recovery_receipt"]["had_launch_checkpoint"] is True
    assert command_job_recovery_state(inflight) == "unknown"
