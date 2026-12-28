"""Unit tests for the swarm ThreadPoolExecutor backpressure gate.

These tests are hermetic: no real worker threads run and the real
``_swarm_pool`` is monkeypatched with a recording fake so we can assert
exactly which submissions the gate lets through. The goal is to prove
that, with a limit set, a burst of dispatches cannot queue unbounded on the executor's
own work queue by growing ``_swarm_futures`` past ``_swarm_capacity``.
"""
from __future__ import annotations

from typing import Any, Callable, List, Tuple

import pytest

from harness.conversation import ConversationalSession
from harness.config import HarnessConfig


class _FakeFuture:
    """Minimal Future stand-in: records callbacks, supports done()/run.

    We do NOT execute submitted work; the gate only cares that the
    future can be registered in ``_swarm_futures`` and can carry a
    done-callback. ``fire_done()`` triggers the callback the same way
    a real Future would when the worker finishes.
    """

    def __init__(self) -> None:
        self._callbacks: List[Callable[["_FakeFuture"], None]] = []
        self._done = False

    def add_done_callback(self, cb: Callable[["_FakeFuture"], None]) -> None:
        self._callbacks.append(cb)

    def fire_done(self) -> None:
        self._done = True
        for cb in list(self._callbacks):
            cb(self)


class _FakePool:
    """Executor stand-in that records ``submit`` calls without running them."""

    def __init__(self) -> None:
        self.calls: List[Tuple[Callable[..., Any], tuple]] = []

    def submit(self, fn: Callable[..., Any], *args: Any) -> _FakeFuture:
        self.calls.append((fn, args))
        return _FakeFuture()


def _fresh_session(monkeypatch: pytest.MonkeyPatch) -> ConversationalSession:
    """Build a Conversation with a recording pool swapped in.

    We do not care about the real thread pool or any downstream state
    for these gate-level tests; we just want the ``_submit_swarm``
    choke point under a controlled ``submit`` observer.
    """
    cfg = HarnessConfig(max_workers=4)
    # Do NOT touch cfg.repo -- tests exercise the gate methods only.
    sess = ConversationalSession(cfg)
    fake = _FakePool()
    # Replace the real ThreadPoolExecutor with the fake recorder. The
    # gate never touches other pool methods (no shutdown / no wait), so
    # this is behavior-preserving for the code paths under test.
    sess._swarm_pool = fake  # type: ignore[assignment]
    # Clear any futures that might have been added during construction
    # (there shouldn't be any, but be defensive so counting is clean).
    with sess._swarm_futures_lock:
        sess._swarm_futures.clear()
    return sess


def _noop() -> None:  # pragma: no cover - never actually invoked
    return None



def test_submit_swarm_never_raises_when_pool_submit_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Regression: the gate must swallow submit-time errors so a broken
    pool does not blow up the pilot loop -- it just reports 'not dispatched'.
    """
    sess = _fresh_session(monkeypatch)

    class _AngryPool:
        def submit(self, fn: Callable[..., Any], *args: Any) -> None:
            raise RuntimeError("pool exploded")

    sess._swarm_pool = _AngryPool()  # type: ignore[assignment]
    # Must return False, must not raise, must not leave anything in
    # the inflight set.
    result = sess._submit_swarm(_noop)
    assert result is False
    assert sess._swarm_inflight() == 0
