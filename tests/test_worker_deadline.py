"""Bounded background edit worker (audit finding #4).

A wedged provider call or a runaway agentic loop must not occupy a _swarm_pool
slot forever. _run_edit_worker_bounded enforces a hard wall-clock deadline: on
expiry it returns None so the caller frees the slot, while success and exceptions
pass through unchanged."""

import tempfile
import threading
import time

import harness.edit_engines as edit_engines
from harness.config import HarnessConfig
from harness.conversation import ConversationalSession
from harness.worker import WorkerResult


def _session():
    cfg = HarnessConfig(driver="stub-oracle-v2", state_dir=tempfile.mkdtemp())
    return ConversationalSession(cfg)


def test_bounded_worker_returns_none_on_timeout(monkeypatch):
    monkeypatch.setenv("HARNESS_WORKER_DEADLINE_SECONDS", "0.1")
    s = _session()

    started = threading.Event()
    release = threading.Event()

    def _slow(*args, **kwargs):
        started.set()
        release.wait(5)  # far past the deadline
        return WorkerResult(ok=True, summary="too late")

    monkeypatch.setattr(edit_engines, "run_edit_worker", _slow)

    t0 = time.monotonic()
    try:
        res = s._run_edit_worker_bounded("do the thing", "")
        elapsed = time.monotonic() - t0

        assert res is None                 # timed out -> caller frees the pool slot
        assert started.is_set()            # the work really started
        assert elapsed < 3                 # returned near the deadline, not after 5s
    finally:
        release.set()
