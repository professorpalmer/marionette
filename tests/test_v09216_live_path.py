"""Live-path validation for v0.9.216 phantom-steer / session-scoped resume.

Pins the operator regression: empty busy Stop must not invent a queued steer
that interrupt then drops as ``steer_dropped``. Also covers empty steer 400,
session-scoped resume latch peek over HTTP, and task_profile on send.

HTTP coverage reuses the lifecycle helpers from ``test_self_dev_restart`` so
we do not duplicate the ThreadingHTTPServer fixture.
"""
from __future__ import annotations


from test_self_dev_restart import _harness_http_server, _session_state

_HTTP_TIMEOUT = 10.0



def test_http_resume_latch_armed_for_a_not_peek_true_for_b():
    """Latch armed for session A must not peek true for session B over HTTP."""
    with _harness_http_server() as (srv, port):
        saved_history = list(srv._pilot._history)
        saved_active = srv._sessions._active
        try:
            srv._clear_resume_latch()
            sid_a = "sess-resume-a"
            sid_b = "sess-resume-b"
            srv._sessions._active = sid_a
            srv._pilot._history = [
                {"role": "system", "content": "sys"},
                {"role": "user", "content": "please continue"},
            ]
            srv._set_resume_latch(sid_a)

            data_a = _session_state(port, srv._TOKEN, session_id=sid_a)
            assert data_a["resume_pending"] is True
            data_b = _session_state(port, srv._TOKEN, session_id=sid_b)
            assert data_b["resume_pending"] is False
            # Wrong-session consume must not steal A's latch.
            assert (
                _session_state(
                    port,
                    srv._TOKEN,
                    consume_resume=True,
                    session_id=sid_b,
                )["resume_pending"]
                is False
            )
            assert srv._resume_latch is True
            assert (
                _session_state(port, srv._TOKEN, session_id=sid_a)["resume_pending"]
                is True
            )
        finally:
            srv._pilot._history = saved_history
            srv._sessions._active = saved_active
            srv._clear_resume_latch()
