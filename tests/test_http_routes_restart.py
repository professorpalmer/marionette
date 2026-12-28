"""POST /api/restart must persist, stop MCP, signal Electron, then self-terminate."""
from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import MagicMock

import harness.api.session_control as sc_api
import harness.backend_restart_signal as restart_signal
import harness.http_routes as routes


def _restart_svc(tmp_path):
    class FakeMcp:
        def __init__(self):
            self.stopped = []

        def stop_all(self):
            self.stopped.append("yes")

    mcp = FakeMcp()
    mcp_svc = SimpleNamespace(mcp=mcp)
    session_svc = SimpleNamespace()
    svc = SimpleNamespace(
        session_control_services=lambda: session_svc,
        diag=lambda *a, **k: None,
        mcp_services=lambda: mcp_svc,
    )
    return svc, mcp



def test_record_boot_restart_outcome_idempotent(tmp_path):
    restart_signal.write_intentional_restart_signal(str(tmp_path), pid=5)
    restart_signal.record_boot_restart_outcome(str(tmp_path))
    first = restart_signal.read_restart_outcome(str(tmp_path))
    (tmp_path / restart_signal.OUTCOME_NAME).write_text(
        json.dumps({**first, "error": "must-not-overwrite"}),
        encoding="utf-8",
    )
    restart_signal.record_boot_restart_outcome(str(tmp_path))
    second = restart_signal.read_restart_outcome(str(tmp_path))
    assert second["error"] == "must-not-overwrite"
    assert second["outcome"] == "ok"
    assert second["requested_at"] == first["requested_at"]



def test_post_restart_prepare_fail_writes_failed_outcome(monkeypatch, tmp_path):
    monkeypatch.setenv("HARNESS_STATE_DIR", str(tmp_path))
    svc, mcp = _restart_svc(tmp_path)
    started: list[int] = []

    monkeypatch.setattr(sc_api, "prepare_session_restart", lambda _svc: (False, "disk full"))
    monkeypatch.setattr(
        routes.threading,
        "Thread",
        lambda *a, **k: started.append(1) or SimpleNamespace(start=lambda: None),
    )

    handler = MagicMock()
    routes._post_restart(handler, {}, svc, svc.mcp_services)

    assert mcp.stopped == []
    assert started == []
    handler._send.assert_called_once()
    status, body = handler._send.call_args[0]
    assert status == 500
    payload = json.loads(body)
    assert payload["ok"] is False
    assert payload["error"] == "disk full"
    assert not (tmp_path / restart_signal.SIGNAL_NAME).exists()
    outcome = restart_signal.read_restart_outcome(str(tmp_path))
    assert outcome is not None
    assert outcome["outcome"] == "failed"
    assert outcome["prepared_ok"] is False
    assert outcome["error"] == "disk full"


def test_post_restart_success_writes_pending_outcome(monkeypatch, tmp_path):
    monkeypatch.setenv("HARNESS_STATE_DIR", str(tmp_path))
    svc, mcp = _restart_svc(tmp_path)

    monkeypatch.setattr(sc_api, "prepare_session_restart", lambda _svc: (True, None))
    monkeypatch.setattr(routes.threading, "Thread", lambda *a, **k: SimpleNamespace(start=lambda: None))

    handler = MagicMock()
    routes._post_restart(handler, {}, svc, svc.mcp_services)

    assert mcp.stopped == ["yes"]
    signal = restart_signal.read_intentional_restart_signal(str(tmp_path))
    assert signal is not None
    outcome = restart_signal.read_restart_outcome(str(tmp_path))
    assert outcome["outcome"] == "pending"
    assert outcome["prepared_ok"] is True
    assert outcome["requested_at"] == signal["at"]
    assert outcome["requested_pid"] == signal["pid"]
