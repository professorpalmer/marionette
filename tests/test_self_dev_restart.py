"""Resume latch: ghost-resume must not fire on mere session view.

`/api/session/state.resume_pending` is an EXPLICIT one-shot latch armed by the
self-edit restart path (`/api/session/persist` or `/api/restart`), not the
generic "transcript ends on a user turn" heuristic. These tests pin both sides
of that contract and keep the self-dev restart flow green.

HTTP coverage uses a real ``ThreadingHTTPServer``. On Windows (especially under
full-suite load) a fire-and-forget serve thread plus unclosed responses can
leave handler threads / sockets racing the next test's global mutations, which
surfaces as a client timeout on ``/api/session/persist``. This module owns the
server lifecycle end-to-end so teardown always joins cleanly.
"""
from __future__ import annotations

import json
import sys
import urllib.request
from contextlib import contextmanager
from typing import Optional

from http_server_support import (
    harness_http_server,
)

# Modest platform-safe client timeout: enough for slow CI disks, short enough
# that a true deadlock fails the job instead of hanging for minutes.
_HTTP_TIMEOUT = 15.0 if sys.platform == "win32" else 5.0
_STRESS_ROUNDS = 8 if sys.platform == "win32" else 12
_SERVE_THREAD_NAME = "test-self-dev-restart-httpd"



@contextmanager
def _harness_http_server():
    """Start the harness with owned request and serve threads."""
    import harness.server as srv

    with harness_http_server(srv, thread_name=_SERVE_THREAD_NAME) as running:
        yield running


def _session_state(
    port: int,
    token: str,
    *,
    consume_resume: bool = False,
    rearm_resume: bool = False,
    session_id: Optional[str] = None,
) -> dict:
    from urllib.parse import quote

    params = []
    if consume_resume:
        params.append("consume_resume=1")
    if rearm_resume:
        params.append("rearm_resume=1")
    if session_id:
        params.append(f"session_id={quote(session_id)}")
    qs = ("?" + "&".join(params)) if params else ""
    req = urllib.request.Request(
        f"http://127.0.0.1:{port}/api/session/state{qs}",
        headers={"X-Harness-Token": token},
        method="GET",
    )
    with urllib.request.urlopen(req, timeout=_HTTP_TIMEOUT) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _post_session_persist(port: int, token: str) -> tuple[int, dict]:
    req = urllib.request.Request(
        f"http://127.0.0.1:{port}/api/session/persist",
        data=b"{}",
        headers={"Content-Type": "application/json", "X-Harness-Token": token},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=_HTTP_TIMEOUT) as resp:
        return resp.status, json.loads(resp.read().decode("utf-8"))



def test_session_state_reports_resume_pending_after_explicit_latch():
    """Self-dev restart: persist arms latch; peek is sticky; consume is one-shot."""
    import harness.server as srv

    saved = list(srv._pilot._history)
    saved_active = srv._sessions._active
    try:
        with _harness_http_server() as (srv, port):
            srv._clear_resume_latch()
            sid = "sess-resume-latch"
            srv._sessions._active = sid
            srv._pilot._history = [
                {"role": "system", "content": "sys"},
                {"role": "user", "content": "please continue"},
            ]
            # Arm via the same endpoint Electron calls before respawn.
            status, payload = _post_session_persist(port, srv._TOKEN)
            assert status == 200
            assert payload["ok"] is True
            assert srv._resume_latch_session_id == sid

            # Plain state polls (StatusBar / runners / switch) must peek only.
            data = _session_state(port, srv._TOKEN, session_id=sid)
            assert data["resume_pending"] is True
            data_peek2 = _session_state(port, srv._TOKEN, session_id=sid)
            assert data_peek2["resume_pending"] is True
            # Wrong session must not see or steal the latch.
            assert _session_state(
                port, srv._TOKEN, session_id="sess-other"
            )["resume_pending"] is False
            assert _session_state(
                port,
                srv._TOKEN,
                consume_resume=True,
                session_id="sess-other",
            )["resume_pending"] is False
            assert srv._resume_latch is True

            # Conversation resume path consumes once.
            data_consume = _session_state(
                port, srv._TOKEN, consume_resume=True, session_id=sid
            )
            assert data_consume["resume_pending"] is True
            data2 = _session_state(
                port, srv._TOKEN, consume_resume=True, session_id=sid
            )
            assert data2["resume_pending"] is False
            data_peek_after = _session_state(port, srv._TOKEN, session_id=sid)
            assert data_peek_after["resume_pending"] is False
    finally:
        srv._pilot._history = saved
        srv._sessions._active = saved_active
        srv._clear_resume_latch()


def test_resume_latch_survives_same_app_run_reload(monkeypatch, tmp_path):
    """Same-process crash respawn: same HARNESS_APP_RUN_ID still adopts the latch."""
    import harness.server as srv

    monkeypatch.setenv("HARNESS_APP_RUN_ID", "run-same")
    monkeypatch.setattr(srv._cfg, "state_dir", str(tmp_path), raising=False)
    srv._clear_resume_latch()
    try:
        srv._set_resume_latch("sess-a")
        assert srv._resume_latch is True
        assert srv._resume_latch_session_id == "sess-a"
        srv._resume_latch = False
        srv._resume_latch_session_id = ""
        srv._load_resume_latch()
        assert srv._resume_latch is True
        assert srv._resume_latch_session_id == "sess-a"
        assert (tmp_path / ".resume_latch").is_file()
    finally:
        srv._clear_resume_latch()


def test_resume_latch_rejected_after_app_relaunch(monkeypatch, tmp_path):
    """Settings / update / full quit: new HARNESS_APP_RUN_ID clears a leftover latch."""
    import harness.server as srv

    monkeypatch.setenv("HARNESS_APP_RUN_ID", "run-old")
    monkeypatch.setattr(srv._cfg, "state_dir", str(tmp_path), raising=False)
    srv._clear_resume_latch()
    try:
        srv._set_resume_latch("sess-a")
        assert (tmp_path / ".resume_latch").is_file()
        monkeypatch.setenv("HARNESS_APP_RUN_ID", "run-new")
        srv._resume_latch = False
        srv._resume_latch_session_id = ""
        srv._load_resume_latch()
        assert srv._resume_latch is False
        assert srv._resume_latch_session_id == ""
        assert not (tmp_path / ".resume_latch").exists()
    finally:
        srv._clear_resume_latch()



def test_legacy_resume_latch_without_session_id_sole_session_only(
    monkeypatch, tmp_path
):
    """v1 disk latch missing session_id: honor only when a single session exists."""
    import harness.server as srv
    import json as _json

    monkeypatch.setenv("HARNESS_APP_RUN_ID", "run-legacy")
    monkeypatch.setattr(srv._cfg, "state_dir", str(tmp_path), raising=False)
    latch = tmp_path / ".resume_latch"
    latch.write_text(
        _json.dumps(
            {"v": 1, "armed": True, "app_run_id": "run-legacy"},
            separators=(",", ":"),
        )
        + "\n",
        encoding="utf-8",
    )
    rows = [{"id": "only-one"}, {"id": "two"}]
    monkeypatch.setattr(
        srv._sessions, "rows", lambda: list(rows), raising=False
    )
    try:
        srv._resume_latch = False
        srv._resume_latch_session_id = ""
        srv._load_resume_latch()
        assert srv._resume_latch is False

        rows[:] = [{"id": "only-one"}]
        latch.write_text(
            _json.dumps(
                {"v": 1, "armed": True, "app_run_id": "run-legacy"},
                separators=(",", ":"),
            )
            + "\n",
            encoding="utf-8",
        )
        srv._resume_latch = False
        srv._resume_latch_session_id = ""
        srv._load_resume_latch()
        assert srv._resume_latch is True
        assert srv._resume_latch_session_id == "only-one"
        assert srv._peek_resume_pending(True, "only-one") is True
        assert srv._peek_resume_pending(True, "other") is False
    finally:
        srv._clear_resume_latch()



def test_session_persist_endpoint_writes_transcript(tmp_path):
    from harness.sessions import load_transcript
    import harness.server as srv

    saved_hist = list(srv._pilot._history)
    saved_active = srv._sessions._active
    saved_state_dir = srv._cfg.state_dir
    try:
        with _harness_http_server() as (srv, port):
            srv._cfg.state_dir = str(tmp_path)
            srv._sessions._active = "sess-persist-test"
            srv._pilot._history = [
                {"role": "system", "content": "sys"},
                {"role": "user", "content": "remember me"},
            ]
            status, payload = _post_session_persist(port, srv._TOKEN)
            assert status == 200
            assert payload["ok"] is True

            restored = load_transcript(str(tmp_path), "sess-persist-test")
            hist = restored.get("history") if isinstance(restored, dict) else restored
            assert any(m.get("content") == "remember me" for m in hist)
    finally:
        srv._pilot._history = saved_hist
        srv._sessions._active = saved_active
        srv._cfg.state_dir = saved_state_dir
        srv._clear_resume_latch()
