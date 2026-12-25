"""One damaged value in ``swarm_local_jobs.json`` kept the backend from its start, or hid all jobs of the app."""
from __future__ import annotations

import json

import pytest

from harness.config import HarnessConfig
from harness.conversation import ConversationalSession
from harness.job_scoping import annotate_job_accounting, apply_job_economics_policy
from harness.job_scoping import filter_local_jobs
from harness.local_job_swarm_view import merge_local_jobs_into_swarm_live

ROW = {"id": "local-1", "goal": "g", "status": "running", "role": "implement", "session_id": "s1", "summary": "",
       "created_at": 1.0, "updated_at": 2.0, "artifacts": [], "launch_checkpoint": None, "terminal_receipt": None,
       "actions": [{"action_id": "a", "kind": "read_file", "goal": "g", "status": "running"}],
       "tasks": [{"id": "t", "status": "running"}], "child_job_ids": [], "terminal_job_ids": [], "children": [],
       "exit_code": None, "canonical": None, "label": "", "origin": "", "adapter": "agentic", "model": "m", "tokens": 1,
       "tokens_in": 1, "tokens_cached": 0, "est_cost_usd": 0.1, "cost_provenance": "", "estimated": False,
       "routing_saved_usd": 0.0, "delegation_saved_usd": 0.0, "cache_saved_usd": 0.0, "route_forecast_usd": None,
       "routing_tokens_compared": 0, "delegation_tokens_compared": 0, "swarm_cache_unpriced_tokens": 0,
       "routing_savings_basis": "", "delegation_savings_basis": "", "delegation_savings_counted": False,
       "swarm_cache_savings_basis": "", "financial_receipt": None, "accounting_owned": True, "accounting_scope": "",
       "batch_id": "", "batch_index": 0, "task_count": 1, "dispatch_id": "", "source": "", "job_kind": ""}
KINDS = [{}, {"job_kind": "run_command", "role": "command"}, {"job_kind": "run_command_batch", "role": "command_batch"},
         {"job_kind": "parallel_wave"}]
ODD = [5, True, "x", [1], [None], {"a": 1}, float("inf"), float("nan"), 10**400,
       {"session_id": "s1", "job_ref": {"job_id": 1}}, {"session_id": "s1", "job_ref": {"wrong": 1}}]


@pytest.mark.parametrize("field", [field for field in ROW if field != "id"])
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
                case = (kind, status, str(value)[:40])
                assert "local-2" in session._local_jobs, case
                if field != "session_id":  # a row with no owner is not a job of this session
                    assert "local-1" in session._local_jobs, case
                rows = filter_local_jobs(session.live_local_jobs(), active_session_id="s1", repo_root=str(tmp_path),
                                         registered_job_ids=["local-1"])
                rows = [apply_job_economics_policy(annotate_job_accounting(
                    row, active_session_id="s1", registered_job_ids=["local-1"])) for row in rows]
                shown = merge_local_jobs_into_swarm_live([], rows)
                assert "local-2" in {row["id"] for row in shown}, case
                json.dumps(shown, allow_nan=False)


@pytest.mark.parametrize("text", ["1e999", "-1e999", "NaN", "Infinity"])
def test_a_number_that_is_not_finite_is_read_as_no_value(text):
    from harness.local_jobs_store import _parse

    assert _parse('{"jobs": [{"id": "a", "created_at": %s, "tokens": 1.5}]}' % text) == {
        "jobs": [{"id": "a", "created_at": None, "tokens": 1.5}]}
