"""Regression coverage for turn admission and abandoned compaction ownership."""
from contextvars import copy_context


from harness.approval_identity import get_approval_turn_id
from harness.config import HarnessConfig
from harness.conversation import ConversationalSession, ConvEvent


def session_at(tmp_path):
    return ConversationalSession(HarnessConfig(state_dir=str(tmp_path)))



def test_stale_send_cleanup_preserves_new_owner(tmp_path, monkeypatch):
    session = session_at(tmp_path)
    initial_turn_id = get_approval_turn_id()

    def suspended(*args, **kwargs):
        yield ConvEvent("notice", {"message": "suspended"})

    monkeypatch.setattr(session, "_send_locked_inner", suspended)
    # Overlapping HTTP requests execute in separate contexts, not nested turns.
    old_context, new_context = copy_context(), copy_context()
    old = session.send("old")
    new = session.send("new")
    try:
        old_context.run(next, old)
        old_turn_id = old_context.run(get_approval_turn_id)
        monkeypatch.setattr(session, "_turn_deadline_seconds", lambda: 1)
        session._busy_since -= 2
        session._busy_last_progress = session._busy_since
        assert session._reap_stuck_turn()
        new_context.run(next, new)
        new_turn_id = new_context.run(get_approval_turn_id)
        assert old_turn_id and new_turn_id and old_turn_id != new_turn_id
        session._state = "streaming"
        session._history[0]["content"] = "new owner prefix"
        old_context.run(old.close)
        assert old_context.run(get_approval_turn_id) == initial_turn_id
        assert new_context.run(get_approval_turn_id) == new_turn_id
        assert session._state == "streaming"
        assert session._history[0]["content"] == "new owner prefix"
        assert session._busy.locked()
    finally:
        old_context.run(old.close)
        new_context.run(new.close)
    assert new_context.run(get_approval_turn_id) == initial_turn_id
    assert get_approval_turn_id() == initial_turn_id


def fat_session(tmp_path, monkeypatch):
    monkeypatch.setattr("harness.compaction_mixin.MIN_COMPACTABLE_TOKENS", 0)
    monkeypatch.setenv("HARNESS_COMPACTION_RESIDUAL", "summary")
    session = ConversationalSession(HarnessConfig(state_dir=str(tmp_path), max_context_tokens=4000))
    session._history = [{"role": "system", "content": "sys"}]
    for i in range(10):
        session._history.extend([
            {"role": "user", "content": f"User message {i}: " + "A" * 150},
            {"role": "assistant", "content": f"Assistant response {i}: " + "B" * 150},
        ])
    return session
