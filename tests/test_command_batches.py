"""Wave 3: durable command-batch supervisor on the Wave 2 command-job seam.

Covers partial batch failure, sibling preservation under parent cancel,
duplicate replay (completed children reused), bounded concurrency,
stop-before-start, and no provider-swarm misclassification.
"""
from __future__ import annotations

import os
import threading
import time
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from harness.command_batches import (
    COMMAND_BATCH_ADAPTER,
    COMMAND_BATCH_KIND,
    COMMAND_BATCH_ROLE,
    cancel_command_batch,
    lookup_command_batch,
    project_command_batch_fields,
    start_command_batch,
)
from harness.command_jobs import lookup_command_job
from harness.local_job_swarm_view import project_local_job_for_swarm_live
from harness.local_jobs import LocalJobsMixin


class _Session(LocalJobsMixin):
    """Minimal LocalJobsMixin host for command-batch tests."""

    def __init__(self, state_dir, repo, session_id="sess-batch", max_workers=2):
        self._local_jobs = {}
        self._local_jobs_lock = threading.RLock()
        self._local_job_cancels = {}
        self._local_jobs_path = os.path.join(state_dir, "swarm_local_jobs.json")
        self.harness_session_id = session_id
        self._state_dir_or_tempdir = state_dir
        self.state_dir = state_dir
        self.config = SimpleNamespace(
            repo=repo, driver="stub-oracle-v2", max_workers=max_workers,
        )
        self._auto_mode = False
        self._auto_command_guard = False
        self._cancel = None
        self._append_action_result = MagicMock()
        self._submit_swarm = MagicMock(return_value=True)
        self._resource_pressure_admit = MagicMock(return_value=True)

    def live_local_jobs(self):
        with self._local_jobs_lock:
            return [dict(j) for j in self._local_jobs.values()]


@pytest.fixture
def session(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    return _Session(str(tmp_path), str(repo)), str(tmp_path), str(repo)


def _wait_batch_terminal(sess, batch_id, timeout=4.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        job = lookup_command_batch(sess, batch_id)
        if job and job.get("status") in (
            "completed", "failed", "cancelled", "timeout", "truncated",
        ):
            return job
        time.sleep(0.02)
    return lookup_command_batch(sess, batch_id)



def test_stop_before_start_leaves_honest_terminal_states(session):
    sess, state_dir, repo = session
    gate = threading.Event()

    def _fake_run(command, cwd=None, timeout=None, cancel_event=None, live=None):
        gate.wait(timeout=2.0)
        if cancel_event is not None and cancel_event.is_set():
            return ("", -1, "cancelled")
        return ("ok\n", 0, "ok")

    with patch(
        "harness.command_policy.run_cancellable",
        side_effect=_fake_run,
    ):
        # Concurrency 1 so later children stay registered while first runs.
        receipt = start_command_batch(
            sess,
            ["echo first", "echo second", "echo third"],
            "a-stop",
            max_concurrency=1,
        )
        batch_id = receipt["batch_id"]
        # Cancel immediately — later children should not start.
        cancel_command_batch(sess, batch_id)
        gate.set()
        batch = _wait_batch_terminal(sess, batch_id)

    statuses = [
        lookup_command_job(sess, cid)["status"]
        for cid in batch["child_job_ids"]
    ]
    # At least the later children must be cancelled (stop-before-start).
    assert statuses.count("cancelled") >= 2
    for cid in batch["child_job_ids"]:
        child = lookup_command_job(sess, cid)
        assert child["status"] in ("completed", "cancelled", "failed")
        assert child.get("terminal_receipt") is not None
        assert child["terminal_receipt"]["status"] == child["status"]



def test_projection_is_command_batch_not_provider_swarm(session):
    sess, state_dir, repo = session
    with patch(
        "harness.command_policy.run_cancellable",
        return_value=("ok\n", 0, "ok"),
    ):
        receipt = start_command_batch(sess, ["echo a", "echo b"], "a-proj")
        batch = _wait_batch_terminal(sess, receipt["batch_id"])

    row = project_local_job_for_swarm_live(batch)
    assert row["role"] == COMMAND_BATCH_ROLE
    assert row["adapter"] == COMMAND_BATCH_ADAPTER
    assert row["job_kind"] == COMMAND_BATCH_KIND
    assert row["accounting_owned"] is True
    assert row["accounting_scope"] == "marionette"
    assert row["source"] == "harness"
    assert "command" not in row
    assert isinstance(row.get("children"), list)
    for child in row["children"]:
        assert "command" not in child
        assert child.get("command_fingerprint")
    fields = project_command_batch_fields(batch)
    assert "command" not in fields
    # Children projected as command role, not agentic swarm workers.
    for cid in batch["child_job_ids"]:
        child_row = project_local_job_for_swarm_live(lookup_command_job(sess, cid))
        assert child_row["role"] == "command"
        assert child_row["adapter"] == "command"
        assert child_row["job_kind"] == "run_command"


def test_partial_batch_failure_preserves_sibling_receipts(session):
    sess, state_dir, repo = session
    commands = ["echo ok-a", "echo fail-b", "echo ok-c"]

    def _fake_run(command, cwd=None, timeout=None, cancel_event=None, live=None):
        if "fail-b" in command:
            return ("fail\n", 2, "error")
        return ("ok\n", 0, "ok")

    with patch(
        "harness.command_policy.run_cancellable",
        side_effect=_fake_run,
    ):
        receipt = start_command_batch(sess, commands, "a-partial")
        batch = _wait_batch_terminal(sess, receipt["batch_id"])

    assert batch["status"] == "failed"
    completed = [
        lookup_command_job(sess, cid)
        for cid in batch["child_job_ids"]
        if lookup_command_job(sess, cid)["status"] == "completed"
    ]
    assert len(completed) == 2
    for child in completed:
        assert child["terminal_receipt"]["status"] == "completed"
        assert child["exit_code"] == 0
