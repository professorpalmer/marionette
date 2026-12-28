"""Faults that needed a change in the files of two groups."""
from __future__ import annotations

import os
import types

import pytest




def test_a_label_and_the_text_of_a_list_do_not_break_the_tools():
    from harness.pilot import PilotAction
    from harness.tool_dispatch import ToolDispatchMixin

    class Session(ToolDispatchMixin):
        def __init__(self):
            self.config = types.SimpleNamespace(repo="")
            self._local_jobs = {}

        def _iter_job_artifact_dicts(self, job_id):
            return []

    ok, status, _ = Session()._do_job_findings(PilotAction(kind="job_findings", arguments={"job_id": "j", "max_bytes": float("inf")}))
    assert status != "exception"



def test_an_empty_error_field_does_not_hide_a_good_result(monkeypatch):
    from harness.mcp_http_client import HttpMcpClient

    client = HttpMcpClient("m", "https://mcp.example/mcp")
    monkeypatch.setattr(client, "_post", lambda *a, **k: {"id": 1, "error": None, "result": {"a": 1}})
    assert client._request_once("tools/call", {}, 1.0) == {"a": 1}


def test_a_copied_session_in_the_background_uses_its_own_state(tmp_path, monkeypatch):
    from harness import server
    from harness.config import HarnessConfig

    seen = []

    class Stop(Exception):
        pass

    def build(config):
        seen.append(config.state_dir)
        raise Stop

    row = {"id": "copy743", "forked_from": {"session_id": "p"}, "workspace_root": str(tmp_path)}
    monkeypatch.setattr(server._sessions, "rows", lambda: [row])
    monkeypatch.setattr(server._sessions, "pilot_preferences", lambda *a, **k: {})
    monkeypatch.setattr(server, "_sessions_state_dir", lambda: str(tmp_path))
    monkeypatch.setattr(server, "_runner_config_snapshot", lambda: HarnessConfig(state_dir=str(tmp_path)))
    monkeypatch.setattr(server, "_build_conversational_pilot", build)
    with pytest.raises(Stop):
        server._ensure_background_runner("copy743")
    assert seen == [os.path.join(str(tmp_path), "fork_runtimes", "copy743")]
