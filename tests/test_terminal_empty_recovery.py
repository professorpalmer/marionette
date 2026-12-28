from __future__ import annotations

from types import SimpleNamespace

from harness.terminal_empty_recovery import (
    RETRY_PROMPT,
    empty_after_tools_decision,
    inject_empty_retry,
    note_tool_batch,
    reset_terminal_empty_recovery,
)


def test_empty_after_success_retries_once_then_fails():
    session = SimpleNamespace(_history=[], _last_tool_batch="none")
    reset_terminal_empty_recovery(session)
    note_tool_batch(session, had_actions=True, had_error=False)
    assert empty_after_tools_decision(session, True) == "ok"
    assert empty_after_tools_decision(session, False) == "retry"
    assert inject_empty_retry(session) == RETRY_PROMPT
    assert session._history[-1]["content"] == RETRY_PROMPT
    assert empty_after_tools_decision(session, False) == "fail"
