"""PR1/PR2/PR3: ActionKind + from_wire parity; dispatch narrowing; kind typing."""

from harness.pilot import (
    PilotAction,
    _coerce_actions,
    _tool_name_to_action,
)


def _assert_field_parity(envelope_act: PilotAction, native_act: PilotAction, fields):
    for name in fields:
        assert getattr(envelope_act, name) == getattr(native_act, name), name



def test_envelope_native_parity_edit_file():
    # Regression: before PR1, _coerce_actions dropped old_str and new_str.
    payload = {
        "path": "src/a.py",
        "old_str": "foo",
        "new_str": "bar",
        "tool_call_id": "tc_edit",
    }
    env = _coerce_actions([{"kind": "edit_file", **payload}])[0]
    nat = _tool_name_to_action("edit_file", payload, tool_call_id="tc_edit")
    _assert_field_parity(env, nat, ("kind", "path", "old_str", "new_str", "tool_call_id"))
    assert env.old_str == "foo" and env.new_str == "bar"



# --- PR2: dispatch narrowing -------------------------------------------------
