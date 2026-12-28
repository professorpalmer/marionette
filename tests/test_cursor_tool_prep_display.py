"""Cursor-native tool_prep must persist into display_transcript by call_id."""

from __future__ import annotations

from harness.config import HarnessConfig
from harness.conversation import ConversationalSession, ConvEvent


def test_persist_cursor_tool_prep_keeps_call_id_slot_before_final_prose():
    cfg = HarnessConfig()
    session = ConversationalSession(cfg)
    session._display_transcript = [
        {"type": "message", "role": "user", "text": "investigate"},
    ]

    session._persist_cursor_tool_prep({
        "name": "Read",
        "goal": "handler.ts",
        "id": "call-disp-1",
        "status": "in_progress",
    })
    assert len(session._display_transcript) == 2
    card = session._display_transcript[1]
    assert card["type"] == "card"
    assert card["id"] == "call-disp-1"
    assert card["call_id"] == "call-disp-1"
    assert card["kind"] == "Read"
    assert card["goal"] == "handler.ts"
    assert card["result"] is None

    # Final prose lands after tools.
    session._display_transcript.append({
        "type": "message", "role": "assistant", "text": "Root cause found.",
    })

    # Late completed status patches in place (does not append after prose).
    session._persist_cursor_tool_prep({
        "name": "Read",
        "goal": "handler.ts",
        "id": "call-disp-1",
        "status": "completed",
    })
    kinds = [r.get("type") for r in session._display_transcript]
    assert kinds == ["message", "card", "message"]
    assert session._display_transcript[1]["result"]["status"] == "complete"
    assert session._display_transcript[1]["call_id"] == "call-disp-1"



def test_host_tool_hint_stays_below_the_message_that_announced_it():
    """A host hint (call id, no lifecycle status) comes in stream order."""
    cfg = HarnessConfig()
    session = ConversationalSession(cfg)
    session._display_transcript = [
        {"type": "message", "role": "user", "text": "go"},
        {"type": "message", "role": "assistant", "channel": "progress",
         "text": "I read both files. Next I run the tests."},
    ]
    session._persist_cursor_tool_prep({
        "name": "run_command",
        "goal": "python3 -m pytest -q",
        "id": "call_host_1",
    })
    assert [r.get("type") for r in session._display_transcript] == [
        "message", "message", "card",
    ]
    assert session._display_transcript[2]["call_id"] == "call_host_1"
    # Only a Cursor-native tool event can come late. The transcript view
    # reads this mark before it moves a card above a final answer.
    assert "native_tool" not in session._display_transcript[2]



def test_persist_cursor_tool_prep_multiple_late_cards_before_final():
    """Multiple late call_ids preserve arrival order before the final assistant."""
    cfg = HarnessConfig()
    session = ConversationalSession(cfg)
    session._display_transcript = [
        {"type": "message", "role": "user", "text": "go"},
        {"type": "message", "role": "assistant", "text": "Checking next."},
        {"type": "message", "role": "assistant", "text": "Done."},
    ]
    session._persist_cursor_tool_prep({
        "name": "Read",
        "goal": "a.ts",
        "id": "call-a",
        "status": "completed",
    })
    session._persist_cursor_tool_prep({
        "name": "Grep",
        "goal": "TODO",
        "id": "call-b",
        "status": "completed",
    })
    rows = session._display_transcript
    assert [r.get("type") for r in rows] == [
        "message", "message", "card", "card", "message",
    ]
    assert rows[1]["text"] == "Checking next."
    assert rows[2]["call_id"] == "call-a"
    assert rows[3]["call_id"] == "call-b"
    assert rows[4]["text"] == "Done."



def test_promoted_native_prep_defers_to_action_result(monkeypatch, tmp_path):
    """Prep promoted into action_start is settled by Marionette action lifecycle."""
    sess = ConversationalSession(HarnessConfig(state_dir=str(tmp_path)))

    def _fake_send_locked(*_a, **_k):
        yield ConvEvent("tool_prep", {
            "name": "read_file",
            "goal": "a.py",
            "id": "call-promo",
            "status": "in_progress",
        })
        yield ConvEvent("action_start", {
            "id": "a1",
            "kind": "read_file",
            "goal": "a.py",
            "call_id": "call-promo",
        })
        yield ConvEvent("action_result", {
            "id": "a1",
            "status": "ok",
            "duration_ms": 12,
        })
        yield ConvEvent("assistant_done", {"text": "done"})

    monkeypatch.setattr(sess, "_send_locked", _fake_send_locked)
    list(sess.send("hi"))
    cards = [
        c for c in sess._display_transcript
        if isinstance(c, dict) and c.get("type") == "card"
    ]
    assert len(cards) == 1
    assert cards[0]["id"] == "a1"
    assert cards[0]["call_id"] == "call-promo"
    # Action result wins — not native complete/interrupted settling.
    assert cards[0]["result"]["status"] == "ok"
    assert cards[0]["result"] is not None
    assert cards[0]["result"].get("status") != "complete"
    assert cards[0]["result"].get("status") != "interrupted"
