"""Machine-authoritative clean-tree claim sanitization."""
from __future__ import annotations

from harness.provenance_sanitize import (
    CLEAN_TREE_REPLACEMENT,
)



def test_finish_sanitizes_summary_and_findings(tmp_path):
    import threading

    from harness.local_jobs import LocalJobsMixin

    class _Host(LocalJobsMixin):
        def __init__(self):
            self._local_jobs = {}
            self._local_jobs_lock = threading.RLock()
            self._local_job_cancels = {}
            self._local_jobs_path = str(tmp_path / "jobs.json")
            self.harness_session_id = "s"
            self.config = type("C", (), {"repo": str(tmp_path), "driver": "d"})()

    host = _Host()
    host._register_local_job(
        "local-clean", "audit", role="analysis", engine="native",
    )
    host._finish_local_job(
        "local-clean",
        ok=True,
        summary="The working tree is clean. Real finding remains.",
        engine="native",
        model="stub",
        worker_provenance={
            "live_dirty_paths_before": ["tracked.txt"],
            "live_dirty_paths_after": ["tracked.txt"],
            "managed_worktree_mode": "managed",
            "worktree_diff_empty": True,
        },
        findings=[
            {
                "type": "finding",
                "headline": "The repository is clean but keys.py ignores legacy",
            },
        ],
    )
    job = host._local_jobs["local-clean"]
    terminal = next(a for a in job["artifacts"] if a["type"] == "analysis")
    assert CLEAN_TREE_REPLACEMENT in terminal["headline"]
    finding = next(a for a in job["artifacts"] if a["type"] == "finding")
    assert CLEAN_TREE_REPLACEMENT in finding["headline"]
    assert "keys.py ignores legacy" in finding["headline"]
    assert "tokens" not in finding
    assert "est_cost_usd" not in finding
    assert finding["execution_ref"]["job_id"] == "local-clean"
    assert finding["execution_ref"]["terminal_artifact_id"] == "local-clean-result"
