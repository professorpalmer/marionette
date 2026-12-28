from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from harness import exec_cmd, exec_report


def _ev(event_kind, **data):
    return SimpleNamespace(kind=event_kind, data=data)


def _edit(aid, path):
    return [
        _ev("action_start", id=aid, kind="edit_file", goal=path),
        _ev("action_result", id=aid, num=1, types=["file"], path=path),
    ]


def _cmd(aid, command, code):
    return [
        _ev("action_start", id=aid, kind="run_command", goal=command),
        _ev("action_result", id=aid, kind="run_command", command=command,
            exit_code=code, status="ok"),
    ]


def _session_with(events):
    class Session:
        _tokens_in = 1200
        _tokens_cached = 800
        _tokens_out = 90

        def __init__(self, cfg):
            self.cfg = cfg
            self._meter_state = {"cost": 0.0123, "cost_known": True}

        def send(self, message, resume=False):
            for ev in events:
                yield ev
            yield _ev("assistant_done")

        def has_pending_swarms(self):
            return False

        def drain_swarm_results(self):
            return iter(())

    return Session


def _run(monkeypatch, tmp_path, events, extra=()):
    monkeypatch.setattr("harness.conversation.ConversationalSession", _session_with(events))
    out = tmp_path / "out"
    out.mkdir()
    code = exec_cmd.run_exec(["task", "--repo", str(tmp_path),
                              "--events", str(out / "events.jsonl"), *extra])
    report_path = out / "report.json"
    report = json.loads(report_path.read_text()) if report_path.exists() else None
    return code, report, out


@pytest.mark.parametrize("command", [
    "pytest -q",
    ".venv/bin/python -m pytest tests -q",
    "cd app && npm test",
    "cargo test --all",
    "go test ./...",
    "make check",
    "FOO=$(git rev-parse HEAD) pytest -q",
    "FOO=$(echo \")\" $(date +%s)) BAR=`uname -m` pytest -q",
    'FOO="$(echo "a b")" pytest -q',
    "FOO=`a \\` b` pytest -q",
    'FOO=$(echo "$(echo ")" b)" c) pytest -q',
    "FOO=1 uv run pytest",
    "timeout 600 go vet ./...",
    "python3 -m unittest discover",
    "'/Users/me/Application Support/venv/bin/python' -m pytest -q",
    "sudo timeout 60 env CI=1 cargo test",
    "poetry run tox -e py39",
])
def test_check_patterns_match(command):
    assert exec_report.is_check_command(command)



def test_verdict_checked(monkeypatch, tmp_path, capsys):
    events = _edit("a1", "src/x.py") + _cmd("a2", "pytest -q", 0)
    code, report, _ = _run(monkeypatch, tmp_path, events)
    assert code == 0
    assert report["verdict"] == "checked"
    assert report["checked_after_last_edit"] == {"ran": True, "command": "pytest -q", "exit_code": 0}
    assert report["files_changed"] == ["src/x.py"]
    assert report["checks"] == [{"command": "pytest -q", "exit_code": 0}]
    assert report["usage"] == {"tokens_in": 1200, "tokens_cached": 800,
                               "tokens_out": 90, "cost_usd": 0.0123}
    err = capsys.readouterr().err
    assert "harness exec: verdict checked" in err and "report.json" in err


def test_verdict_check_failed(monkeypatch, tmp_path):
    events = _edit("a1", "x.py") + _cmd("a2", "pytest -q", 0) + _cmd("a3", "go test ./...", 1)
    _, report, _ = _run(monkeypatch, tmp_path, events)
    assert report["verdict"] == "check_failed"
    assert report["checked_after_last_edit"]["exit_code"] == 1



def test_old_green_check_before_the_last_edit_is_unchecked(monkeypatch, tmp_path):
    events = _edit("a1", "x.py") + _cmd("a2", "pytest -q", 0) + _edit("a3", "y.py")
    _, report, _ = _run(monkeypatch, tmp_path, events)
    assert report["verdict"] == "unchecked"
    assert report["files_changed"] == ["x.py", "y.py"]



def test_failed_edit_is_a_tool_error_not_an_edit(monkeypatch, tmp_path):
    events = [
        _ev("action_start", id="a1", kind="edit_file", goal="x.py"),
        _ev("action_result", id="a1", error="old_str not found"),
    ]
    _, report, _ = _run(monkeypatch, tmp_path, events)
    assert report["verdict"] == "no_edits"
    assert report["tool_errors"] == {"edit_file": 1}
    assert report["tool_error_count"] == 1



def test_report_failure_does_not_change_the_run(monkeypatch, tmp_path, capsys):
    def boom(*a, **k):
        raise RuntimeError("disk full")

    monkeypatch.setattr(exec_report, "write_report", boom)
    events = _edit("a1", "x.py") + _cmd("a2", "pytest -q", 0)
    code, report, _ = _run(monkeypatch, tmp_path, events)
    assert code == 0 and report is None
    assert "report not written: disk full" in capsys.readouterr().err
