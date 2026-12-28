"""Background swarm results carry the same current-run evidence boundary.

A backgrounded job settles turns after its dispatch, so its result lands in the
transcript surrounded by older conclusions. Without the boundary the pilot has
no way to tell which run produced which line — the exact failure mode the
synchronous digest already guards. These tests hold the drain path to the same
contract, and hold it to degrading quietly (the drain runs on the chat hot path
under the single-writer lock and must never raise).
"""

from __future__ import annotations

import tempfile

import pytest

from harness.config import HarnessConfig
from harness.conversation import ConversationalSession
from harness.swarm_run_facts import clear_probe_cache


@pytest.fixture(autouse=True)
def _stub_environment_probe(monkeypatch):
    clear_probe_cache()
    monkeypatch.setattr(
        "harness.environment_fingerprint.compute_environment_fingerprint",
        lambda cwd, strict=True: ({
            "tool_paths": {"pyright": "~/n/pyright", "tsc": ""},
            "browser_path": "",
            "puppetmaster_version": "1.21.5",
            "mcp_server_names": ["discord-mcp"],
        }, ""),
    )
    yield
    clear_probe_cache()


def _session(tmp_path):
    cfg = HarnessConfig(driver="stub-oracle-v2", state_dir=tempfile.mkdtemp())
    cfg.repo = str(tmp_path)
    return ConversationalSession(cfg)


def _assistant_messages(session):
    return [m["content"] for m in session._history if m["role"] == "assistant"]



def test_raw_store_rows_restore_exact_current_job_attribution(tmp_path):
    session = _session(tmp_path)
    criterion = "the router keeps rejected alternatives"
    session._local_jobs["job_bg_raw_store"] = {
        "id": "job_bg_raw_store",
        "cwd": str(tmp_path),
        "acceptance_criteria": [criterion],
    }
    session._swarm_results.put({
        "job_id": "job_bg_raw_store",
        "objective": "audit the router",
        "result": {
            "applied": True,
            "files": [],
            "summary": "one finding",
            "ar_list": [],
            "artifacts": [{
                "type": "finding",
                "job_id": "job_bg_raw_store",
                "task_id": "task_current",
                "headline": "harness/router.py:88 retains rejected alternatives",
                "acceptance_criteria": [{
                    "criterion": criterion,
                    "status": "passed",
                    "evidence": "harness/router.py:88",
                }],
            }],
        },
    })

    list(session.drain_swarm_results())

    message = next(
        m for m in _assistant_messages(session) if "job_bg_raw_store" in m
    )
    assert "Direct execution provenance: 1/1 non-routing artifacts." in message
    assert f"[verified] {criterion}" in message
