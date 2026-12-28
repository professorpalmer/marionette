"""SessionActionStore — illegal transitions, snapshot/restore, TurnInputMode."""
from __future__ import annotations

import json

import pytest

from harness.session_actions import (
    ActionKind,
    DeliveryPolicy,
    SessionActionIllegalTransition,
    SessionActionStore,
    TurnInputMode,
    WakePolicy,
)



def test_snapshot_restore_is_json_safe_and_committible():
    store = SessionActionStore()
    store.set_current_turn_id("turn-9")
    store.admit(ActionKind.STEER, "keep going", images=["/tmp/a.png"])
    store.admit(
        ActionKind.MAILBOX,
        "later",
        delivery=DeliveryPolicy.WHEN_RUN_IDLE,
        wake=WakePolicy.ON_IDLE,
    )
    snap = store.snapshot()
    encoded = json.dumps(snap)
    loaded = json.loads(encoded)
    assert loaded["current_turn_id"] == "turn-9"
    assert loaded["closed"] is False
    assert [row["kind"] for row in loaded["actions"]] == ["steer", "mailbox"]
    assert loaded["actions"][0]["images"] == ["/tmp/a.png"]

    other = SessionActionStore()
    other.restore(loaded)
    assert other.current_turn_id == "turn-9"
    assert [a.kind.value for a in other] == ["steer", "mailbox"]
    assert other.drain_ready(DeliveryPolicy.WHEN_RUN_IDLE)[0].text == "later"
    assert [a.text for a in other] == ["keep going"]


def test_turn_input_mode_start_if_idle_vs_steer():
    idle = SessionActionStore()
    started = idle.admit_turn_input("begin", TurnInputMode.START_IF_IDLE, idle=True)
    assert started.kind is ActionKind.START
    assert idle.current_turn_id

    busy = SessionActionStore()
    busy.set_current_turn_id("live")
    with pytest.raises(SessionActionIllegalTransition) as exc:
        busy.admit_turn_input("nope", TurnInputMode.START_IF_IDLE, idle=False)
    assert exc.value.code == "start_if_idle_busy"

    steered = busy.admit_turn_input(
        "course correct",
        TurnInputMode.STEER,
        expected_turn_id="live",
        idle=False,
    )
    assert steered.kind is ActionKind.STEER

    either = SessionActionStore()
    assert either.admit_turn_input("go", TurnInputMode.START_OR_STEER, idle=True).kind is ActionKind.START
    running = SessionActionStore()
    running.set_current_turn_id("t2")
    assert (
        running.admit_turn_input("go", TurnInputMode.START_OR_STEER, idle=False).kind
        is ActionKind.STEER
    )



def test_admit_front_reorders_existing_input_id():
    store = SessionActionStore()
    older = store.admit(ActionKind.STEER, "older", input_id="steer-1")
    mid = store.admit(ActionKind.MAILBOX, "mid", input_id="mail-1")
    store.admit(ActionKind.STEER, "newer", input_id="steer-2")
    again = store.admit_front(ActionKind.MAILBOX, "ignored-on-dedupe", input_id="mail-1")
    assert again is mid
    assert [a.id for a in store] == ["mail-1", "steer-1", "steer-2"]
    assert [a.text for a in store] == ["mid", "older", "newer"]
    assert list(store)[0] is mid
    assert list(store)[1] is older



def test_command_id_pin_live_after_settle():
    store = SessionActionStore()
    first = store.admit(ActionKind.STEER, "once", input_id="cmd-1")
    store.drain_ready(DeliveryPolicy.NEXT_TURN_BOUNDARY, kinds=(ActionKind.STEER,))
    store.settle("cmd-1")
    again = store.admit(ActionKind.STEER, "ignored", input_id="cmd-1")
    assert again is first
    assert len(store) == 0
