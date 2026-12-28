"""Bounded nested worker action sanitization + local-job persistence."""
from __future__ import annotations

import json
import os

import pytest

from harness.config import HarnessConfig
from harness.conversation import ConvEvent, ConversationalSession
from harness.job_actions import (
    MAX_ACTION_ERROR_CHARS,
    sanitize_action_row,
    sanitize_worker_event,
    upsert_action_row,
)


def test_sanitize_strips_secrets_and_bounds_error():
    huge = "x" * (MAX_ACTION_ERROR_CHARS + 50)
    ev = ConvEvent("action_result", {
        "id": "a1",
        "kind": "run_command",
        "goal": "pytest",
        "error": huge,
        "stdout": "SECRET_OUTPUT",
        "args": ["--token", "abc"],
        "env": {"API_KEY": "nope"},
    })
    row = sanitize_worker_event(ev)
    assert row is not None
    assert row["action_id"] == "a1"
    assert row["kind"] == "run_command"
    assert row["goal"] == "pytest"
    assert row["status"] == "failed"
    assert "SECRET_OUTPUT" not in row.values()
    assert "API_KEY" not in str(row)
    assert len(row["error"]) <= MAX_ACTION_ERROR_CHARS
    assert "stdout" not in row
    assert "args" not in row
    assert "env" not in row



def test_status_is_monotonic_against_late_start_and_failed_upgrade():
    actions = [sanitize_action_row(
        action_id="a1", kind="read_file", goal="x.py", status="complete",
    )]
    late_start = sanitize_action_row(
        action_id="a1", kind="read_file", goal="x.py", status="running",
    )
    out = upsert_action_row(actions, late_start)
    assert out[0]["status"] == "complete"

    failed = [sanitize_action_row(
        action_id="a2", kind="edit_file", goal="y.py", status="failed", error="nope",
    )]
    late_complete = sanitize_action_row(
        action_id="a2", kind="edit_file", goal="y.py", status="complete",
    )
    out2 = upsert_action_row(failed, late_complete)
    assert out2[0]["status"] == "failed"
    assert out2[0]["error"] == "nope"

    # Terminal result may still settle a running row.
    running = [sanitize_action_row(
        action_id="a3", kind="write_file", goal="z.py", status="running",
    )]
    done = sanitize_action_row(
        action_id="a3", kind="write_file", goal="z.py", status="complete", duration_ms=4,
    )
    out3 = upsert_action_row(running, done)
    assert out3[0]["status"] == "complete"
    assert out3[0]["duration_ms"] == 4



def test_local_job_actions_persist_and_deep_copy(tmp_path):
    sd = str(tmp_path)
    first = ConversationalSession(HarnessConfig(state_dir=sd))
    first._register_local_job("local-abcd1234", "implement nested", role="implement")
    first._upsert_local_job_action(
        "local-abcd1234",
        ConvEvent("action_start", {"id": "c1", "kind": "read_file", "goal": "f.py"}),
    )
    first._ingest_local_job_events("local-abcd1234", [
        ConvEvent("action_result", {
            "id": "c1", "kind": "read_file", "goal": "f.py", "duration_ms": 9,
        }),
        ConvEvent("action_start", {"id": "c2", "kind": "write_file", "goal": "f.py"}),
        ConvEvent("action_result", {
            "id": "c2", "kind": "write_file", "goal": "f.py", "error": "nope",
        }),
    ])

    live = first.live_local_jobs()
    job = next(j for j in live if j["id"] == "local-abcd1234")
    assert [a["action_id"] for a in job["actions"]] == ["c1", "c2"]
    assert job["actions"][0]["status"] == "complete"
    assert job["actions"][1]["status"] == "failed"

    # Deep-copy: mutating the live snapshot must not mutate session state.
    job["actions"][0]["goal"] = "MUTATED"
    assert first._local_jobs["local-abcd1234"]["actions"][0]["goal"] == "f.py"

    second = ConversationalSession(HarnessConfig(state_dir=sd))
    reloaded = second._local_jobs["local-abcd1234"]
    assert [a["action_id"] for a in reloaded["actions"]] == ["c1", "c2"]
    assert reloaded["actions"][1]["error"] == "nope"



def test_reload_heals_running_actions_and_strips_tamper(tmp_path):
    path = os.path.join(str(tmp_path), "swarm_local_jobs.json")
    payload = {
        "jobs": [{
            "id": "local-stale",
            "goal": "g",
            "status": "running",
            "role": "implement",
            "adapter": "native",
            "model": "native",
            "session_id": "",
            "cwd": "",
            "label": "",
            "created_at": 1.0,
            "updated_at": 1.0,
            "task_count": 1,
            "tokens": 0,
            "est_cost_usd": 0.0,
            "artifacts": [],
            "tasks": [{"id": "local-stale-w0", "role": "implement (native)",
                       "instruction": "g", "status": "running", "adapter": "native"}],
            "actions": [{
                "action_id": "r1",
                "kind": "read_file",
                "goal": "a.py",
                "status": "running",
                "stdout": "LEAK",
                "env": {"K": "V"},
                "command": "echo secret",
                "duration_ms": None,
                "error": "",
            }],
        }],
    }
    with open(path, "w", encoding="utf-8") as f:
        json.dump(payload, f)

    sess = ConversationalSession(HarnessConfig(state_dir=str(tmp_path)))
    job = sess._local_jobs["local-stale"]
    assert job["status"] == "cancelled"
    assert job["actions"][0]["status"] == "failed"
    assert "restart" in job["actions"][0]["error"]
    assert "stdout" not in job["actions"][0]
    assert "env" not in job["actions"][0]
    assert "command" not in job["actions"][0]
    assert "LEAK" not in str(job["actions"])


def test_progressive_upsert_does_not_mutate_display_transcript(tmp_path):
    sess = ConversationalSession(HarnessConfig(state_dir=str(tmp_path)))
    sess._register_local_job("local-job1", "do work")
    sess._display_transcript.append({
        "type": "card",
        "id": "a1",
        "kind": "run_implement",
        "goal": "do work",
        "result": {"job_id": "local-job1", "status": "pending"},
    })
    sess._upsert_local_job_action(
        "local-job1",
        ConvEvent("action_start", {"id": "t1", "kind": "read_file", "goal": "x.py"}),
    )
    assert "actions" not in sess._display_transcript[0]
    # Safe drain mirror attaches for reload durability.
    sess._mirror_local_job_actions_to_display("local-job1")
    card = sess._display_transcript[0]
    assert card["actions"][0]["action_id"] == "t1"
    assert card["worker_id"] == "local-job1"



def _finish_completed(sess, job_id):
    sess._finish_local_job(job_id, ok=True, summary="done")


def _finish_cancelled(sess, job_id):
    assert sess.cancel_local_job(job_id) is True
    assert sess._local_jobs[job_id]["status"] == "cancelled"


@pytest.mark.parametrize(
    "finish,expected_status,expected_error",
    [
        pytest.param(_finish_completed, "complete", None, id="completed"),
        pytest.param(_finish_cancelled, "failed", "cancelled", id="cancelled"),
    ],
)
def test_post_terminal_late_start_follows_parent(tmp_path, finish, expected_status, expected_error):
    sess = ConversationalSession(HarnessConfig(state_dir=str(tmp_path)))
    sess._register_local_job("local-term3", "do work")
    finish(sess, "local-term3")
    snap = sess._ingest_local_job_events("local-term3", [
        ConvEvent("action_start", {"id": "n1", "kind": "edit_file", "goal": "b.py"}),
    ])
    assert snap[-1]["action_id"] == "n1"
    assert snap[-1]["status"] == expected_status
    if expected_error is None:
        assert not snap[-1].get("error")
    else:
        assert snap[-1].get("error") == expected_error
    assert all(a["status"] != "running" for a in snap)



def test_assistant_done_settles_missing_action_result_cards(tmp_path, monkeypatch):
    """Turn finalization must settle orphan result:null display cards."""
    sess = ConversationalSession(HarnessConfig(state_dir=str(tmp_path)))

    def _fake_send_locked(*_a, **_k):
        yield ConvEvent("action_start", {
            "id": "a-orphan",
            "kind": "read_file",
            "goal": "missing.py",
        })
        yield ConvEvent("assistant_done", {"text": "done"})

    monkeypatch.setattr(sess, "_send_locked", _fake_send_locked)
    list(sess.send("hi"))
    card = next(
        c for c in sess._display_transcript
        if isinstance(c, dict) and c.get("id") == "a-orphan"
    )
    assert card.get("result") is not None
    assert card["result"].get("error") == "missing action_result"
    assert card["result"].get("status") == "interrupted"
