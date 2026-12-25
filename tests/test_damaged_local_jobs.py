"""One damaged value in ``swarm_local_jobs.json`` kept the backend from its start."""
from __future__ import annotations

import json

import pytest

from harness.config import HarnessConfig
from harness.conversation import ConversationalSession

ROW = {"id": "local-1", "goal": "g", "status": "running", "role": "implement", "session_id": "s1", "summary": "",
       "created_at": 1.0, "updated_at": 2.0, "artifacts": [], "launch_checkpoint": None, "terminal_receipt": None,
       "actions": [{"action_id": "a", "kind": "read_file", "goal": "g", "status": "running"}],
       "tasks": [{"id": "t", "status": "running"}], "child_job_ids": [], "terminal_job_ids": [], "children": [],
       "exit_code": None}
KINDS = [{}, {"job_kind": "run_command", "role": "command"}, {"job_kind": "run_command_batch", "role": "command_batch"},
         {"job_kind": "parallel_wave"}]
ODD = [5, True, "x", [1], [None], {"a": 1}]


@pytest.mark.parametrize("field", [field for field in ROW if field not in ("id", "session_id")])
def test_the_backend_starts_with_a_damaged_job(tmp_path, field):
    config = HarnessConfig(driver="stub-oracle-v2", state_dir=str(tmp_path / "state"), repo=str(tmp_path))
    session = ConversationalSession(config)
    session.harness_session_id = "s1"
    path = tmp_path / "jobs.json"
    session._local_jobs_path = str(path)
    good = {**ROW, "id": "local-2", "status": "complete", "summary": "the good one"}
    for kind in KINDS:
        for status in ("running", "completed"):
            for value in ODD:
                path.write_text(json.dumps({"jobs": [{**ROW, "status": status, **kind, field: value}, good]}), encoding="utf-8")
                session._local_jobs.clear()
                session._load_local_jobs()
                assert {"local-1", "local-2"} <= set(session._local_jobs), (kind, status, value)
                assert len(session.live_local_jobs()) >= 1
