"""Unit tests for SessionRunnerRegistry (Phase B slice 1 — no server wiring)."""

from __future__ import annotations

import threading
from types import SimpleNamespace

import pytest

from harness.session_runners import (
    LeaseExhaustedError,
    SessionRunnerRegistry,
    _is_busy,
)


def _busy_runner() -> SimpleNamespace:
    lock = threading.Lock()
    lock.acquire()
    return SimpleNamespace(_busy=lock, _state="executing")


def _idle_runner() -> SimpleNamespace:
    return SimpleNamespace(_busy=threading.Lock(), _state="idle")


def _awaiting_swarm_runner() -> SimpleNamespace:
    """Mirrors ConversationalSession: _state idle, turn free, swarms pending."""
    return SimpleNamespace(
        _busy=threading.Lock(),
        _state="idle",
        is_turn_busy=lambda: False,
        has_pending_swarms=lambda: True,
        state=lambda: "awaiting_swarm",
        _swarm_futures={"fut-1"},
    )



def test_lease_eviction_drops_idle_when_over_cap():
    reg = SessionRunnerRegistry(max_concurrent_sessions=2)
    reg.get_or_create("idle-old", _idle_runner)
    reg.get_or_create("busy", _busy_runner)
    assert len(reg) == 2

    created = reg.get_or_create("new", _idle_runner)
    assert created is not None
    assert "idle-old" not in reg.ids()
    assert reg.get("idle-old") is None
    assert reg.get("busy") is not None
    assert reg.get("new") is created
    assert len(reg) == 2



@pytest.mark.parametrize(
    ("runner_fields", "lock_held", "expected"),
    [
        pytest.param(
            {
                "_state": "idle",
                "is_turn_busy": lambda: False,
                "has_pending_swarms": lambda: True,
                "state": lambda: "awaiting_swarm",
                "_swarm_futures": {"fut-1"},
            },
            False,
            True,
            id="pending_swarms_despite_idle_turn_and_state",
        ),
        # state() == awaiting_swarm is enough when has_pending_swarms is absent.
        pytest.param(
            {"_state": "idle", "is_turn_busy": lambda: False, "state": lambda: "awaiting_swarm"},
            False,
            True,
            id="awaiting_swarm_via_state",
        ),
        # Non-empty _swarm_futures counts as busy without public swarm helpers.
        pytest.param(
            {"_state": "idle", "is_turn_busy": lambda: False, "_swarm_futures": {"a"}},
            False,
            True,
            id="swarm_futures_attr_fallback",
        ),
        # is_turn_busy False must not resurrect via locked _busy (Stop path).
        pytest.param(
            {"_state": "thinking", "is_turn_busy": lambda: False, "has_pending_swarms": lambda: False},
            True,
            False,
            id="stop_holds_idle_without_swarms",
        ),
        pytest.param(
            {"_state": "thinking", "is_turn_busy": lambda: False, "has_pending_swarms": lambda: True},
            True,
            True,
            id="stop_holds_idle_but_pending_swarm",
        ),
    ],
)
def test_is_busy(runner_fields, lock_held, expected):
    lock = threading.Lock()
    if lock_held:
        lock.acquire()
    runner = SimpleNamespace(_busy=lock, **runner_fields)
    assert _is_busy(runner) is expected


def test_awaiting_swarm_runner_not_evicted_as_idle():
    """Lease eviction must retain swarm-waiting runners (they are busy)."""
    reg = SessionRunnerRegistry(max_concurrent_sessions=2)
    reg.get_or_create("swarm", _awaiting_swarm_runner)
    reg.get_or_create("busy", _busy_runner)

    with pytest.raises(LeaseExhaustedError):
        reg.get_or_create("new", _idle_runner)

    assert set(reg.ids()) == {"swarm", "busy"}
