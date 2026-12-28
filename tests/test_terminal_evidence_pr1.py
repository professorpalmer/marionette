"""PR 1: complete terminal evidence for every single job.

Public-boundary RED: exact (job_id, task_id, artifact_id, sha256, type) sets
must agree across the job snapshot, the durable receipt, and the pilot
synthesis manifest. First-N / handle-first projections are not authority.
"""
from __future__ import annotations

import json
import tempfile
from unittest.mock import patch

from harness.config import HarnessConfig
from harness.conversation import ConversationalSession


def _identity(job_id, row):
    return (
        str(job_id),
        str(row.get("task_id") or ""),
        str(row.get("id") or ""),
        str(row.get("sha256") or ""),
        str(row.get("type") or ""),
    )


def _session(tmp_path):
    cfg = HarnessConfig(driver="stub-oracle-v2", state_dir=tempfile.mkdtemp())
    cfg.repo = str(tmp_path)
    return ConversationalSession(cfg)



def test_await_and_apply_ar_list_is_unbounded(tmp_path):
    import subprocess

    session = _session(tmp_path)
    artifacts = [
        {
            "id": f"art-{i}",
            "task_id": f"task-{i}",
            "sha256": f"sha-{i}",
            "type": "finding",
            "payload": {"claim": f"claim {i}", "report": f"report {i}"},
        }
        for i in range(12)
    ]
    original_run = subprocess.run

    def mock_run(cmd, *args, **kwargs):
        if isinstance(cmd, list) and any(arg == "await" for arg in cmd):
            return subprocess.CompletedProcess(cmd, 0, stdout="ok", stderr="")
        if isinstance(cmd, list) and any(arg == "artifacts" for arg in cmd):
            return subprocess.CompletedProcess(
                cmd, 0, stdout=json.dumps(artifacts), stderr="",
            )
        return original_run(cmd, *args, **kwargs)

    with patch("subprocess.run", side_effect=mock_run):
        res = session._await_and_apply_job("job_pr1_pm")

    assert len(res["ar_list"]) == 12
    assert len(res["artifacts"]) == 12
    got = {_identity("job_pr1_pm", r) for r in res["ar_list"]}
    expected = {
        ("job_pr1_pm", f"task-{i}", f"art-{i}", f"sha-{i}", "finding")
        for i in range(12)
    }
    assert got == expected
