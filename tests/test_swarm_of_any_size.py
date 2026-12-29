"""A swarm has as many workers as the pilot asks for, and it can research with no project open."""
from __future__ import annotations

import json
import subprocess
import sys
import threading
from pathlib import Path

import pytest

from harness.pilot import parse_pilot_turn
from harness.send_loop_dispatch import _render_swarm_delivery_manifest
from pmharness import bridge
from pmharness.intent import DriverIntent

sys.path.insert(0, str(Path(__file__).parent / "fixtures"))
import fake_openai_model  # noqa: E402

from test_bridge_agentic_swarm_routing import _CapturingWorkerSpec, _capture_agentic_swarm  # noqa: E402
from test_sealed_canary import Backend  # noqa: E402


def _swarm(**args):
    return parse_pilot_turn(json.dumps({"say": "", "actions": [{"kind": "run_swarm", **args}]})).actions[0]


def test_the_pilot_can_ask_for_one_worker_for_each_task():
    act = _swarm(tasks=[f"part {n}" for n in range(200)], web=True)
    assert len(act.tasks) == 200 and act.web is True
    assert act.goal == "200 tasks, the first: part 0"
    assert _swarm(goal="g").tasks == [] and _swarm(goal="g").web is False
    assert _swarm(goal="g", tasks='["a", "b"]').tasks == ["a", "b"]



@pytest.mark.parametrize("web", [False, True])
def test_each_task_has_its_own_worker_and_brief(monkeypatch, tmp_path, web):
    tasks = [f"look at part {n}" for n in range(1, 51)]
    _capture_agentic_swarm(monkeypatch, tmp_path, DriverIntent(
        action="run_swarm", goal="Compare the parts", tasks=tasks, web=web))
    specs = _CapturingWorkerSpec._last_captured
    assert len({s.role for s in specs}) == 50
    for n, (spec, task) in enumerate(zip(specs, tasks), 1):
        assert "Compare the parts" in spec.instruction and f"your task, {n} of 50" in spec.instruction
        assert sum(f"{t}\n" in spec.instruction for t in tasks) == 1 and f"{task}\n" in spec.instruction
        assert spec.payload["allow_web"] is web
        assert ("web_search(query)" in spec.instruction) is web



def test_a_task_can_name_where_its_worker_starts_on_the_web(monkeypatch, tmp_path):
    tasks = ["[Forum] what failed?", "[1] who was first?", "[papers]"]
    for web in (True, False):
        _capture_agentic_swarm(monkeypatch, tmp_path, DriverIntent(
            action="run_swarm", goal="Who made it?", tasks=tasks, web=web))
        specs = _CapturingWorkerSpec._last_captured
        assert [s.payload.get("web_start") for s in specs] == (["forum", None, "papers"] if web else [None] * 3)
        assert ("[Forum]" in specs[0].instruction) is not web and "what failed?" in specs[0].instruction
        assert "[1] who was first?" in specs[1].instruction


def test_a_web_swarm_shows_what_only_one_worker_found(tmp_path):
    for sub in ("home", "proj", "tmp"):
        (tmp_path / sub).mkdir()
    server = fake_openai_model.serve(0)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    backend = Backend(tmp_path, server.server_address[1], window="200000")
    try:
        backend.post("/api/sessions/create", {})
        backend.chat("TOOL run_swarm " + json.dumps(
            {"goal": "CNRY who made it", "web": True, "tasks": ["[archive] old names", "critics", "users"]}))
    finally:
        backend.stop()
        server.shutdown()
    starts = {text.split("Where to start on the web: ")[1][:40] for text in server.seen if "Where to start on the web: " in text}
    assert len(starts) == 3 and any("old books" in line for line in starts)
    assert any("One source, not confirmed" in text for text in server.seen)


def test_each_role_of_a_swarm_reaches_its_model(tmp_path):
    from pmharness.intent import ROLE_LENSES

    for sub in ("home", "proj", "tmp"):
        (tmp_path / sub).mkdir()
    subprocess.run(["git", "init", "-q", str(tmp_path / "proj")], check=True)
    (tmp_path / "proj" / "a.py").write_text("x = 1\n", encoding="utf-8")
    server = fake_openai_model.serve(0)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    backend = Backend(tmp_path, server.server_address[1], window="200000")
    roles = ["explore", "conflict-auditor", "pipeline-mapper"]
    try:
        backend.post("/api/sessions/create", {})
        backend.chat("TOOL run_swarm " + json.dumps({"goal": "CNRY look at this", "roles": roles}))
    finally:
        backend.stop()
        server.shutdown()
    for role in roles:
        seen = [text for text in server.seen
                if ROLE_LENSES[role][:60] in text and "CURRENT-DISPATCH EVIDENCE RULE" in text]
        assert seen, role
        # A swarm reads the folder of the user, so no text about a private copy.
        assert not any("disposable managed worker worktree" in text for text in seen)


def _row(task, kind, headline, **more):
    return {"id": f"{task}-{kind}", "type": kind, "task_id": task, "headline": headline,
            "execution_ref": {"job_id": "job"}, **more}


def test_the_result_names_claims_sources_and_silent_workers_first():
    rows = [_row(f"t{n}", "routing", "", role=f"task-{n}") for n in range(1, 4)]
    rows += [_row(f"t{n}", "verification", "a long brief " * 30) for n in (1, 2)]
    rows += [
        _row("t3", "verification", "worker failed", failure="rate_limited", detail="HTTP 429 from the provider"),
        _row("t2", "finding", "B is slower", body="B is slower than A by 12 percent.",
             evidence=["https://b.example", "https://b2.example"]),
        _row("t1", "finding", "A is fast", evidence=["https://a.example"]),
        _row("t1", "gist", "A is fast"),
    ]
    text = _render_swarm_delivery_manifest("job", rows, {"pm_artifacts": 9, "available_to_inspect": 9})
    order = ["1 gist, 3 routing, 2 verification", "Workers with no finding: task-3", "A is fast (", "evidence: https://a.example",
             "task-1 artifact://job/t1-finding", "B is slower (", "evidence: https://b.example; https://b2.example",
             "B is slower than A by 12 percent.", "worker failed",
             "rate_limited: HTTP 429 from the provider"]
    places = [text.find(part) for part in order]
    assert -1 not in places and places == sorted(places), text
    assert "a long brief" not in text



def test_a_manifest_row_names_each_source():
    from harness.send_loop_dispatch import _is_substantive_artifact, _manifest_row

    row = {"type": "finding", "id": "x", "headline": "h", "evidence": ["a.py:10", "a.py:1"]}
    assert "evidence: a.py:10; a.py:1" in _manifest_row(row, "j", {})
    assert "evidence:" not in _manifest_row({**row, "evidence": ["a.py:10"]}, "j", {})
    page = _manifest_row({**row, "evidence": ["https://example.com/docs/page.html"]}, "j", {})
    assert "locus=none" in page and "evidence: https://example.com/docs/page.html" in page
    long_claim = "The lock in harness/state.py:42 is held while the callback runs"
    assert _is_substantive_artifact({"body": "  ", "headline": long_claim})
    assert not _is_substantive_artifact({"headline": "The tests won by a ratio of about 3:1 in each of the runs"})



def test_a_short_finding_with_a_file_for_evidence_is_a_finding():
    from harness.send_loop_dispatch import _is_substantive_artifact

    row = {"type": "finding", "headline": "The lock is never released"}
    assert _is_substantive_artifact({**row, "evidence": ["harness/state.py:42"]})
    assert not _is_substantive_artifact(row)
    assert not _is_substantive_artifact({**row, "evidence": ["I looked at it"]})



def test_a_cut_does_not_show_half_a_key():
    from harness.job_expert import text

    key = "ghp_" + "a1B2" * 9
    assert text(f"key {key} end", 14) == "key"
    assert key[:6] not in text(key, 14)
    assert text("TOKEN=x", 10) == "TOKEN=REDA"
    assert text("one two three", 7) == "one two" and text("aaa bbb ccc", 8).split() == ["aaa", "bbb"]
    assert text("abcdef", 3) == "abc"



def _broken_swarm(monkeypatch, tmp_path, ends, *, extra=()):
    """Run a swarm whose engine stops with an error after each worker ended as ``ends`` says."""
    from puppetmaster.models import Artifact, ArtifactType, Task, TaskStatus
    from puppetmaster.orchestrator import Orchestrator

    def run(self, goal, *, on_job_created=None, **_):
        job = self.store.create_job(goal)
        on_job_created(job)

        def save(task, kind, payload):
            self.store.save_artifact(Artifact(job.id, task.id, kind, "worker", payload, 0.9, ["a.py:1"]))

        for n, end in enumerate(ends):
            task = Task(job.id, f"task-{n}", "x", status=TaskStatus.COMPLETE if end == "ok" else TaskStatus.FAILED)
            self.store.save_task(task)
            if end == "marker":
                save(task, ArtifactType.FINDING, {"claim": "no structured findings", "failure": "no_structure"})
            elif end == "ok":
                save(task, ArtifactType.FINDING, {"claim": f"claim {n} in a.py:1"})
            else:
                save(task, ArtifactType.VERIFICATION, {"check": "run", "result": "failed", "failure": end})
        for payload in extra:
            save(task, ArtifactType.VERIFICATION, payload)
        raise RuntimeError("swarm exited with incomplete tasks: " + "; ".join(
            f"task-{n} t{n} failed" for n, end in enumerate(ends) if end != "ok"))

    monkeypatch.setattr(Orchestrator, "run", run)
    monkeypatch.setenv("HARNESS_SWARM_ADAPTER", "demo")
    monkeypatch.setenv("HARNESS_ALLOW_DEMO_SWARM", "1")
    return bridge.execute_intent(DriverIntent(action="run_swarm", goal="g"), state_dir=str(tmp_path / "pm"))


def test_one_failed_worker_does_not_cost_the_findings_of_the_others(monkeypatch, tmp_path):
    result = _broken_swarm(monkeypatch, tmp_path, ["ok", "http_status:400", "ok", "cancelled"])
    assert result.status == "partial: 2 of 4 workers finished, 1 failed, 1 stopped"
    assert [a["headline"] for a in result.artifacts if a["type"] == "finding"] == ["claim 0 in a.py:1", "claim 2 in a.py:1"]


def test_a_swarm_with_no_finding_is_still_an_error_and_names_a_few_workers(monkeypatch, tmp_path):
    with pytest.raises(RuntimeError) as error:
        _broken_swarm(monkeypatch, tmp_path, ["http_status:400"] * 20)
    assert "and 12 more" in str(error.value) and len(str(error.value)) < 1500
