from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

from harness import exec_cmd

ROOT = Path(__file__).resolve().parents[1]


def _ev(kind, **data):
    return SimpleNamespace(kind=kind, data=data)


class _FakeSession:
    """Turn 1 starts a background job; the job finishes; the pilot resumes."""

    def __init__(self, cfg):
        self.cfg = cfg
        self.sends = []
        self.polls = 0

    def send(self, message, resume=False):
        self.sends.append((message, resume))
        if not resume:
            yield _ev("message", text="dispatched")
            yield _ev("assistant_done")
        else:
            yield _ev("message", text="summary of worker results")
            yield _ev("assistant_done")

    def has_pending_swarms(self):
        return self.polls == 0

    def drain_swarm_results(self):
        self.polls += 1
        if self.polls == 1:
            yield _ev("swarm_result", job_id="local-1")
            yield _ev("pilot_resume", job_id="local-1")


def test_exec_resumes_the_pilot_after_background_work(monkeypatch, tmp_path, capsys):
    made = []

    def factory(cfg):
        made.append(_FakeSession(cfg))
        return made[-1]

    monkeypatch.setattr("harness.conversation.ConversationalSession", factory)
    monkeypatch.setattr(exec_cmd, "POLL_SECONDS", 0)
    events = tmp_path / "events.jsonl"

    code = exec_cmd.run_exec(["fix it", "--repo", str(tmp_path), "--events", str(events)])

    assert code == 0
    assert made[0].sends == [("fix it", False), ("", True)]
    out = capsys.readouterr().out
    assert "dispatched" in out and "summary of worker results" in out
    kinds = [json.loads(line)["kind"] for line in events.read_text().splitlines()]
    assert kinds.count("pilot_resume") == 1 and kinds[-1] == "assistant_done"


def test_exec_returns_1_on_an_error_event(monkeypatch, tmp_path):
    class Failing(_FakeSession):
        def send(self, message, resume=False):
            yield _ev("error", error="provider down")

        def has_pending_swarms(self):
            return False

        def drain_swarm_results(self):
            return iter(())

    monkeypatch.setattr("harness.conversation.ConversationalSession", Failing)
    assert exec_cmd.run_exec(["task", "--repo", str(tmp_path)]) == 1
