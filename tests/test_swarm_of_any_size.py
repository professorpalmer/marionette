"""A swarm has as many workers as the pilot asks for, and it can research with no project open."""
from __future__ import annotations

import json
import subprocess
import sys
import threading
from pathlib import Path

import pytest

from harness.pilot import parse_pilot_turn
from harness.pilot_guards import swarm_objective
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


def test_another_task_list_is_another_swarm():
    first, same, other = (_swarm(goal="g", tasks=t) for t in (["a", "b"], ["b", "a"], ["a", "c"]))
    assert swarm_objective(first) == swarm_objective(same) != swarm_objective(other)
    assert swarm_objective(_swarm(goal="g", web=True)) != swarm_objective(_swarm(goal="g")) == "g"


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


def test_fifty_research_workers_with_no_project_all_report(tmp_path):
    """Real backend, real Puppetmaster workers, a local stand-in for the model."""
    for sub in ("home", "proj", "tmp"):
        (tmp_path / sub).mkdir()
    server = fake_openai_model.serve(0)
    threading.Thread(target=server.serve_forever, daemon=True).start()

    def task(n):
        finding = {"type": "finding", "claim": f"CNRYclaim-{n:02d}-end of part {n}", "evidence": [f"https://example.org/{n}"]}
        return f"CNRY part {n}\nTOOL submit_findings " + json.dumps({"artifacts": [finding]})

    backend = Backend(tmp_path, server.server_address[1], window="200000")
    try:
        sid = json.loads(backend.post("/api/sessions/create", {}))["id"]
        out = backend.chat("TOOL run_swarm " + json.dumps(
            {"goal": "CNRY research", "tasks": [task(n) for n in range(50)], "web": True}))
        history = json.loads((backend.state / "transcripts" / f"{sid}.json").read_text())["history"]
    finally:
        backend.stop()
        server.shutdown()
    # Each worker reads how to research, not only its task.
    assert sum("a search snippet is not proof" in seen for seen in server.seen) >= 50
    # The pilot gets the finding of each worker, not a part of them.
    result = next((str(m["content"]) for m in history if m["role"] == "tool"), out[-3000:])
    assert "evidence: https://example.org/7\n" in result
    assert "THIN SWARM" not in result and "DEGRADED" not in result
    assert "Workers with no finding" not in result
    assert [n for n in range(50) if f"CNRYclaim-{n:02d}-end" not in result] == [], result[:3000]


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


def test_the_details_of_many_findings_share_the_room():
    rows = [_row(f"t{n}", "finding", f"claim {n}", body=f"claim {n} " + "detail " * 400) for n in range(300)]
    text = _render_swarm_delivery_manifest("job", rows, {})
    assert all(f"claim {n} (" in text for n in range(300)) and len(text) < 64_000


def test_two_task_lists_are_two_swarms():
    from types import SimpleNamespace
    from harness.pilot_guards import plumbing_swarm_fingerprint, swarm_objective

    def key(*tasks, web=False, goal="Audit"):
        return plumbing_swarm_fingerprint(swarm_objective(SimpleNamespace(goal=goal, tasks=list(tasks), web=web)))

    keys = [key(), key(web=True), key("check auth", "check billing"), key("check auth check billing"),
            key("check", "auth check billing")]
    assert len(set(keys)) == len(keys)
    assert key("b", "a") == key("a", " B ") and key() == key(goal=" audit ")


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


def test_research_needs_no_code_index(monkeypatch, tmp_path, capsys):
    from pmharness import bridge

    monkeypatch.setenv("HARNESS_REQUIRE_CODEGRAPH", "1")
    bridge._warn_if_unindexed(str(tmp_path), web=True)
    assert capsys.readouterr().err == ""
    with pytest.raises(RuntimeError):
        bridge._warn_if_unindexed(str(tmp_path))


def test_more_sources_than_a_row_shows_are_counted():
    from harness.send_loop_dispatch import _manifest_row

    row = {"id": "x", "type": "finding", "headline": "h", "evidence": [f"s{n}.py:{n}" for n in range(1, 7)]}
    assert "s4.py:4; and 2 more in the full record" in _manifest_row(row, "j", {})
    assert "more in the full record" not in _manifest_row({**row, "evidence": ["s1.py:1", "s2.py:2"]}, "j", {})


def test_a_short_finding_with_a_file_for_evidence_is_a_finding():
    from harness.send_loop_dispatch import _is_substantive_artifact

    row = {"type": "finding", "headline": "The lock is never released"}
    assert _is_substantive_artifact({**row, "evidence": ["harness/state.py:42"]})
    assert not _is_substantive_artifact(row)
    assert not _is_substantive_artifact({**row, "evidence": ["I looked at it"]})


@pytest.mark.parametrize("cited, locus", [
    ("/etc/app/conf.py:12", "/etc/app/conf.py:12"),
    ("see .github/ci.yml:3", ".github/ci.yml:3"),
    ("(../a/b.py:4)", "../a/b.py:4"),
    ("~/notes/a.md", "~/notes/a.md"),
    (r"C:\x\a.py:9", r"C:\x\a.py:9"),
    ("file:///etc/a.conf:2", "/etc/a.conf:2"),
    ("https://a.example/c.py then src/d.py:1", "src/d.py:1"),
    ("FILE:///etc/a.conf:2", "/etc/a.conf:2"),
    ("file:///C:/x/a.py:3", "C:/x/a.py:3"),
    ("file://localhost/etc/a.conf", "/etc/a.conf"),
    ("profile: a.py", "a.py"),
    ("node_modules/.bin/x", ""),
    ("src/v1.2/run then src/a.py:5", "src/a.py:5"),
    ("a.py:3/4", "a.py:3"),
    ("a ratio of 3/4.5 in src/a.py:7", "src/a.py:7"),
    ("from v1/v2.0 to man/ls.1", "man/ls.1"),
    ("...a.py", "a.py"),
    ("datetime.utcnow", ""),
])
def test_the_place_of_a_finding_is_the_whole_path(cited, locus):
    from harness.swarm_run_facts import _extract_locus

    assert _extract_locus(cited) == locus


def test_a_cut_does_not_show_half_a_key():
    from harness.job_expert import text

    key = "ghp_" + "a1B2" * 9
    assert text(f"key {key} end", 14) == "key"
    assert key[:6] not in text(key, 14)
    assert text("TOKEN=x", 10) == "TOKEN=REDA"
    assert text("one two three", 7) == "one two" and text("aaa bbb ccc", 8).split() == ["aaa", "bbb"]
    assert text("abcdef", 3) == "abc"


@pytest.mark.parametrize("path", [
    "a.py", "src/a.py", "/etc/a.conf", "./a.py", "../../a.md", ".github/ci.yml", ".eslintrc.json", "~/.zsh/a.zsh",
    "../.github/a.yml", "/.a/b.py", "C:\\x\\a.py", "C:/x/a.py", "\\\\srv\\s\\a.txt", "a-b/c_d.test.tsx",
    "node_modules/.bin/x.js", "src/v1.2/a.py", "a/../b.py", "x/y.tar.gz",
])
def test_a_path_comes_back_whole_from_each_sentence(path):
    from harness.swarm_run_facts import _extract_locus

    for cited in (path, path + ":7"):
        for line in ("{}", "see {} now", "({})", "`{}`", "'{}'", "at: {},", "={};", "in {}.", "https://x.example/z.py {}"):
            assert _extract_locus(line.format(cited)) == cited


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
        _broken_swarm(monkeypatch, tmp_path, ["http_status:400"] * 300)
    assert "and 292 more" in str(error.value) and len(str(error.value)) < 1500


def test_a_mark_of_a_failed_worker_is_no_finding(monkeypatch, tmp_path):
    with pytest.raises(RuntimeError):
        _broken_swarm(monkeypatch, tmp_path, ["marker", "marker"])


def test_a_worker_that_changed_files_is_still_an_error(monkeypatch, tmp_path):
    with pytest.raises(RuntimeError):
        _broken_swarm(monkeypatch, tmp_path, ["ok"], extra=[{"check": "diff", "result": "failed", "failure": "analysis_worker_diff"}])
