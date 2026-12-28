from __future__ import annotations

from types import SimpleNamespace

from harness.log_reconstruction import check_outbound_reconstruction



def test_frozen_system_mismatch_is_logged_when_append_only():
    messages = [{"role": "user", "content": "hi"}]
    session = SimpleNamespace(
        _append_only=True,
        _frozen_system_prompt="frozen",
        _history=[{"role": "system", "content": "frozen"}] + messages,
        _elide_stale_reads=lambda msgs: list(msgs),
    )
    assert check_outbound_reconstruction(session, messages, "other") is False
    assert session._last_log_reconstruction["reason"] == "system"
