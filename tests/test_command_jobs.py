"""Wave 2: opt-in durable background ``run_command`` jobs.

Covers registration-before-start, terminal persistence, output caps/spill
metadata, restart-safe lookup, accounting ownership, and secret-free command
metadata. Foreground ``run_command`` stays synchronous and also registers a
``local-cmd-*`` tracker row so Stop / search_state can find it.
"""
from __future__ import annotations

from tests._isolation import isolated_patch
import os
import threading
import time
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from harness.command_jobs import (
    build_pending_receipt,
    command_fingerprint,
    lookup_command_job,
    secret_free_command_preview,
    start_background_run_command,
)
from harness.local_jobs import LocalJobsMixin
from harness.pilot import PilotAction
from harness.send_loop_phases import dispatch_local_action


# A hang guard, not a pass budget: each wait ends when the job ends.
# 3 s was too short for a busy Windows runner (run 43905665588).
_JOB_WAIT_SECONDS = 30.0


class _Session(LocalJobsMixin):
    """Minimal LocalJobsMixin host (no ConversationalSession)."""

    def __init__(self, state_dir, repo, session_id="sess-cmd"):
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



def test_secret_free_command_metadata_redacts_tokens():
    cmd = "curl -H 'Authorization: Bearer sk-abcdef0123456789' https://example.com"
    preview = secret_free_command_preview(cmd)
    assert "sk-abcdef0123456789" not in preview
    assert "REDACTED" in preview
    fp = command_fingerprint(cmd)
    assert len(fp) == 64
    assert fp == command_fingerprint(cmd)
    assert "Bearer" not in fp



def test_terminal_background_command_receipt_is_idempotent_for_its_action(session):
    sess, _state_dir, repo = session
    sess._display_transcript = [{
        "type": "card",
        "id": "a-delivery",
        "kind": "run_command",
        "result": {"status": "running"},
    }]
    act = PilotAction(kind="run_command", command="echo receipt", background=True)
    with isolated_patch("harness.command_jobs", "threading", "Thread", return_value=MagicMock()):
        pending = start_background_run_command(sess, act, "a-delivery")
    assert sess._finish_command_job(
        pending["job_id"], status="completed", summary="exit 0", exit_code=0,
    ) is True

    first = sess.drain_command_job_receipts()
    assert first
    replay = sess.drain_command_job_receipts()
    assert replay == first
    assert first[0]["id"] == "a-delivery"
    assert first[0]["job_id"] == pending["job_id"]
    assert first[0]["terminal_receipt"]["status"] == "completed"
    assert sess._display_transcript[0]["result"]["status"] == "completed"


def test_terminal_persistence_and_restart_safe_lookup(session):
    sess, state_dir, repo = session
    act = PilotAction(kind="run_command", command="echo done", background=True)

    with patch(
        "harness.command_policy.run_cancellable",
        return_value=("done\n", 0, "ok"),
    ):
        receipt = start_background_run_command(sess, act, "a-term")
        job_id = receipt["job_id"]
        # Allow the daemon thread to finish.
        deadline = time.time() + _JOB_WAIT_SECONDS
        while time.time() < deadline:
            job = sess.get_local_job(job_id)
            if job and job.get("status") in ("completed", "failed", "cancelled"):
                break
            time.sleep(0.02)

    job = lookup_command_job(sess, job_id)
    assert job is not None
    assert job["status"] == "completed"
    assert job["terminal_receipt"]["status"] == "completed"
    assert job["exit_code"] == 0
    assert job["accounting_owned"] is True
    assert job["accounting_scope"] == "marionette"
    assert job["source"] == "harness"

    # Simulate backend restart: new host loads the same path.
    restarted = _Session(state_dir, repo, session_id="sess-cmd")
    restarted._load_local_jobs()
    reloaded = lookup_command_job(restarted, job_id)
    assert reloaded is not None
    assert reloaded["status"] == "completed"
    assert reloaded["terminal_receipt"]["status"] == "completed"
    assert reloaded["command_fingerprint"] == command_fingerprint("echo done")



def test_background_dispatch_returns_pending_receipt(session):
    sess, state_dir, repo = session
    act = PilotAction(kind="run_command", command="echo bg", background=True)

    release = threading.Event()
    def held_command(*args, **kwargs):
        assert release.wait(3), "test did not release command"
        return "bg\n", 0, "ok"

    try:
        with patch("harness.command_policy.run_cancellable", side_effect=held_command):
            events = list(dispatch_local_action(sess, act, "a-bg", True, []))
            assert len(events) == 1
            data = events[0].data
            assert data["status"] in {"registered", "running"}
            assert data["terminal_receipt"] is None
            release.set()
            deadline = time.time() + _JOB_WAIT_SECONDS
            while time.time() < deadline:
                if sess.get_local_job(data["job_id"]).get("status") == "completed":
                    break
                time.sleep(0.01)
    finally:
        release.set()
    assert data["job_id"].startswith("local-cmd-")
    assert data["action_id"] == "a-bg"
    assert data["command_fingerprint"] == command_fingerprint("echo bg")
    assert data["adapter"] == "command"
    assert data["mode"] == "background"
    assert data["accounting_owned"] is True
    assert data["accounting_scope"] == "marionette"
    assert data["terminal_receipt"] is None
    # Wait for terminal so the suite does not leak a live process.
    deadline = time.time() + _JOB_WAIT_SECONDS
    while time.time() < deadline:
        job = sess.get_local_job(data["job_id"])
        if job and job.get("status") in ("completed", "failed", "cancelled"):
            break
        time.sleep(0.02)
    receipt = build_pending_receipt(sess.get_local_job(data["job_id"]))
    assert receipt["terminal_receipt"]["status"] == "completed"



def test_background_cancel_preserves_partial_output(session):
    """Launched cancel must keep partial stdout (worker owns the receipt)."""
    sess, state_dir, repo = session
    started = threading.Event()
    release = threading.Event()
    partial = "partial-stdout-line\n"

    def _fake_run(command, cwd=None, timeout=None, cancel_event=None, live=None):
        started.set()
        deadline = time.time() + 3.0
        while time.time() < deadline:
            if cancel_event is not None and cancel_event.is_set():
                break
            time.sleep(0.02)
        release.wait(timeout=2.0)
        return (partial + "\n\n[interrupted by user]", 130, "cancelled")

    act = PilotAction(kind="run_command", command="echo partial", background=True)
    with patch(
        "harness.command_policy.run_cancellable",
        side_effect=_fake_run,
    ):
        receipt = start_background_run_command(sess, act, "a-partial-cancel")
        job_id = receipt["job_id"]
        assert started.wait(timeout=2.0)
        # Launch checkpoint must exist so cancel is cooperative, not empty-finish.
        assert isinstance(sess.get_local_job(job_id).get("launch_checkpoint"), dict)
        assert sess.cancel_local_job(job_id) is True
        # Must not have emptied the receipt before the worker returns.
        mid = sess.get_local_job(job_id)
        assert mid["status"] in ("registered", "running")
        assert mid.get("terminal_receipt") is None
        release.set()

        deadline = time.time() + _JOB_WAIT_SECONDS
        while time.time() < deadline:
            job = sess.get_local_job(job_id)
            if job and job.get("status") in ("completed", "failed", "cancelled"):
                break
            time.sleep(0.02)

    job = sess.get_local_job(job_id)
    assert job["status"] == "cancelled"
    assert job["terminal_receipt"]["status"] == "cancelled"
    assert "partial-stdout-line" in (job.get("output") or "")
    # Exactly one terminal receipt — late empty cancel must not have won first.
    assert job["terminal_receipt"].get("summary")
    pub = build_pending_receipt(job, include_output=True)
    assert "partial-stdout-line" in pub.get("output", "")


def test_unlaunched_cancel_is_immediate_empty(session):
    """Registered without launch checkpoint → honest stop-before-start."""
    sess, state_dir, repo = session
    sess._register_command_job(
        "local-cmd-unlaunch",
        command="sleep 999",
        action_id="a-unlaunch",
        cwd=repo,
    )
    assert sess.cancel_local_job("local-cmd-unlaunch") is True
    job = sess.get_local_job("local-cmd-unlaunch")
    assert job["status"] == "cancelled"
    assert job["terminal_receipt"]["status"] == "cancelled"
    assert (job.get("output") or "") == ""



def test_null_command_auto_guard_does_not_fail_open(session):
    """None command must not AttributeError-skip the full-auto danger gate.

    Pre-fix: command.encode threw, except Exception: pass swallowed it, and
    execution continued with command=None (fail-open). Foreground tool_dispatch
    already used ``act.command or ""``; background must match.
    """
    sess, state_dir, repo = session
    from harness.command_jobs import _run_registered_command_job

    sess._auto_mode = True
    sess._auto_command_guard = True
    sess._register_command_job(
        "local-cmd-none",
        command="placeholder",
        action_id="a-none",
        cwd=repo,
    )
    ran = []

    def _track_run(cmd, **kwargs):
        ran.append(cmd)
        return ("", 0, "ok")

    with patch(
        "harness.command_policy.run_cancellable",
        side_effect=_track_run,
    ):
        _run_registered_command_job(sess, "local-cmd-none", None, repo)

    # Gate normalized None -> "" (non-danger) and proceeded; never ran None.
    assert ran == [""]
    job = sess.get_local_job("local-cmd-none")
    assert job["status"] == "completed"


def test_public_receipt_omits_spill_path(session):
    """build_pending_receipt must never expose local filesystem spill_path."""
    sess, state_dir, repo = session
    huge = "Y" * (60 * 1024)
    act = PilotAction(kind="run_command", command="yes", background=True)

    with patch(
        "harness.command_policy.run_cancellable",
        return_value=(huge, 0, "ok"),
    ):
        receipt = start_background_run_command(sess, act, "a-spill-pub")
        job_id = receipt["job_id"]
        deadline = time.time() + _JOB_WAIT_SECONDS
        while time.time() < deadline:
            job = sess.get_local_job(job_id)
            if job and job.get("status") == "completed":
                break
            time.sleep(0.02)

    job = sess.get_local_job(job_id)
    assert job.get("spill_path") or job.get("spill_uri")
    # Internal row may retain the path for recovery.
    pub = build_pending_receipt(job, include_output=True)
    assert "spill_path" not in pub
    assert pub.get("output_spilled") is True
    assert pub.get("spill_uri") or pub.get("output")
    assert "output_chars" in pub
    # Nested terminal_receipt must also stay path-free.
    term = pub.get("terminal_receipt") or {}
    assert "spill_path" not in term


def test_auto_guard_classify_error_blocks_job(session):
    """When classify_command raises in the full-auto danger gate, the job
    must be marked failed and run_cancellable must NEVER be called (fail-
    closed, not fail-open)."""
    from harness.command_jobs import _run_registered_command_job

    sess, state_dir, repo = session

    sess._auto_mode = True
    sess._auto_command_guard = True
    sess._register_command_job(
        "local-cmd-guard-err",
        command="echo hello",
        action_id="a-guard-err",
        cwd=repo,
    )

    called_run_cancellable = []

    def _track_run(cmd, **kwargs):
        called_run_cancellable.append(cmd)
        return ("", 0, "ok")

    with patch(
        "harness.command_policy.classify_command",
        side_effect=RuntimeError("simulated classify failure"),
    ), patch(
        "harness.command_policy.run_cancellable",
        side_effect=_track_run,
    ):
        _run_registered_command_job(sess, "local-cmd-guard-err", None, repo)

    # Must never have called run_cancellable (fail-closed).
    assert called_run_cancellable == []

    job = sess.get_local_job("local-cmd-guard-err")
    assert job is not None
    assert job["status"] == "failed"
    # _finish_command_job stores the summary in the terminal_receipt (and as the
    # artifact headline), not as a top-level job["summary"] key.
    receipt = job.get("terminal_receipt") or {}
    assert "BLOCKED: auto guard error:" in receipt.get("summary", "")
    assert "simulated classify failure" in receipt.get("summary", "")
    assert job.get("exit_code") == -1



def test_load_local_jobs_does_not_upsert_foreign_parallel_wave(tmp_path):
    from harness.config import HarnessConfig
    from harness.conversation import ConversationalSession

    repo = tmp_path / "repo"
    repo.mkdir()
    cfg_a = HarnessConfig(driver="stub-oracle-v2", state_dir=str(tmp_path))
    cfg_a.repo = str(repo)
    sess_a = ConversationalSession(cfg_a)
    sess_a.harness_session_id = "sess-a"
    sess_a._register_parallel_wave(
        "wave-foreign",
        child_job_ids=["job_dugout"],
        objective="Dugout swarm",
        action_id="a-foreign",
    )
    pending_a = [
        row for row in sess_a._display_transcript
        if isinstance(row, dict) and row.get("type") == "swarm_pending"
    ]
    assert len(pending_a) == 1
    assert pending_a[0].get("session_id") == "sess-a"

    cfg_b = HarnessConfig(driver="stub-oracle-v2", state_dir=str(tmp_path))
    cfg_b.repo = str(repo)
    sess_b = ConversationalSession(cfg_b)
    sess_b.harness_session_id = "sess-b"
    pending_b = [
        row for row in sess_b._display_transcript
        if isinstance(row, dict) and row.get("type") == "swarm_pending"
    ]
    assert pending_b == []
    exported = sess_b.export_display_transcript()
    assert not any(
        isinstance(row, dict) and row.get("type") == "swarm_pending"
        for row in exported
    )



@pytest.mark.parametrize('command', [
    'codegraph index --quiet',
    'python -m puppetmaster codegraph init --index --quiet',
])
def test_codegraph_dispatch_auto_background(session, command):
    sess, _, repo = session
    act = PilotAction(kind='run_command', command=command, repo=repo)
    sess._do_run_command = MagicMock()
    with isolated_patch("harness.command_jobs", "threading", "Thread") as thread:
        events = list(dispatch_local_action(sess, act, 'a-index', True, []))
    sess._do_run_command.assert_not_called()
    data = events[0].data
    assert data['mode'] == 'background'
    assert data['cwd'] == repo
    assert data['action_id'] == 'a-index'
    assert 'observable indexing' in data['message']
    runtime_command = thread.call_args.kwargs['args'][2]
    if command.startswith('codegraph'):
        assert '-m puppetmaster codegraph index' in runtime_command
        assert data['command_preview'] == runtime_command
    else:
        assert runtime_command == command.replace(' --quiet', '')
    assert '--quiet' not in runtime_command
    assert data['command_fingerprint'] == command_fingerprint(runtime_command)
