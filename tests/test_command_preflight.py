"""Hermetic tests for workspace-aware run_command preflight.

Rewrites must be unambiguous and filesystem-driven: a dummy .venv python
or webapp/package.json in tmp_path is enough. No network, no real
interpreters, no subprocess.
"""
from __future__ import annotations

import os
from types import SimpleNamespace
from unittest.mock import patch


from harness.command_preflight import (
    classify_env_prerequisite_failure,
    resolve_command_preflight,
)
from harness.pilot import PilotAction
from harness.tool_dispatch import ToolDispatchMixin


def _venv_python(repo):
    if os.name == "nt":
        path = repo / ".venv" / "Scripts" / "python.exe"
    else:
        path = repo / ".venv" / "bin" / "python"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("", encoding="utf-8")
    return path


def _dispatch_session(repo_path, state_dir=""):
    return SimpleNamespace(
        config=SimpleNamespace(repo=str(repo_path), state_dir=state_dir),
        state_dir=state_dir,
        harness_session_id="sess-preflight",
        _auto_mode=False,
        _auto_command_guard=False,
        _cancel=None,
    )



def test_bare_pytest_becomes_venv_module(tmp_path):
    venv_py = _venv_python(tmp_path)
    result = resolve_command_preflight("pytest tests/foo.py -q", str(tmp_path))
    assert result["rewritten"] is True
    assert result["kind"] == "interpreter_rewrite"
    assert result["argv"] == [str(venv_py), "-m", "pytest", "tests/foo.py", "-q"]



def test_node_clients_use_webapp_when_root_has_no_package_json(tmp_path):
    webapp = tmp_path / "webapp"
    webapp.mkdir()
    (webapp / "package.json").write_text("{}", encoding="utf-8")
    for client in ("npx", "pnpm", "yarn"):
        command = "%s test" % client
        result = resolve_command_preflight(command, str(tmp_path))
        assert result["rewritten"] is True, client
        assert result["kind"] == "cwd_rewrite"
        assert result["command"] == command
        assert result["cwd"] == str(webapp)



def test_empty_and_malformed_commands_return_original(tmp_path):
    empty = resolve_command_preflight("", str(tmp_path))
    assert empty["rewritten"] is False
    assert empty["command"] == ""
    assert empty["cwd"] == str(tmp_path)

    malformed = resolve_command_preflight('echo "unterminated', str(tmp_path))
    assert malformed["rewritten"] is False
    assert malformed["command"] == 'echo "unterminated'



def test_env_prerequisite_failure_shapes():
    assert (
        classify_env_prerequisite_failure(
            "python -m pytest",
            1,
            "ModuleNotFoundError: No module named 'pytest'",
        )
        == "env_prerequisite"
    )
    assert (
        classify_env_prerequisite_failure(
            "npm test",
            1,
            "npm ERR! enoent Could not read package.json: Error: ENOENT: "
            "no such file or directory, open '/repo/package.json'",
        )
        == "env_prerequisite"
    )
    assert (
        classify_env_prerequisite_failure(
            "python x.py",
            127,
            "bash: python: command not found",
        )
        == "env_prerequisite"
    )
    assert (
        classify_env_prerequisite_failure(
            "python3 x.py",
            1,
            "ModuleNotFoundError: No module named 'yaml'",
        )
        is None
    )
    assert classify_env_prerequisite_failure("true", 0, "ok") is None
    assert classify_env_prerequisite_failure("grep needle .", 1, "") is None


def test_do_run_command_receives_rewritten_interpreter(tmp_path):
    venv_py = _venv_python(tmp_path)
    session = _dispatch_session(tmp_path)
    act = PilotAction(kind="run_command", command="python -m pytest -q")
    captured = {}

    def fake_run(command, cwd=None, timeout=None, cancel_event=None):
        captured["command"] = command
        captured["cwd"] = cwd
        return ("ok\n", 0, "ok")

    with patch("harness.command_policy.run_cancellable", side_effect=fake_run):
        ok, status, val = ToolDispatchMixin._do_run_command(session, act)

    assert ok is True and status == "success"
    assert captured["command"].split()[0] == str(venv_py)
    assert "-m pytest -q" in captured["command"]
    assert captured["cwd"] == str(tmp_path)
    assert val["cwd"] == str(tmp_path)
    assert val["rewritten"] is True
    assert val.get("preflight_reason")
    assert "failure_class" not in val



def test_do_run_command_rechecks_danger_rewrite_in_auto(tmp_path):
    session = _dispatch_session(tmp_path)
    session._auto_mode = True
    session._auto_command_guard = True
    session._approved_commands = set()
    session.consume_command_approval = lambda command_hash: False
    act = PilotAction(kind="run_command", command="echo hi")
    ran = []

    def fake_run(command, cwd=None, timeout=None, cancel_event=None):
        ran.append(command)
        return ("ok\n", 0, "ok")

    with patch(
        "harness.command_preflight.resolve_command_preflight",
        return_value={"command": "rm -rf /", "cwd": str(tmp_path), "rewritten": True},
    ), patch("harness.command_policy.run_cancellable", side_effect=fake_run):
        ok, status, val = ToolDispatchMixin._do_run_command(session, act)

    assert ok is False
    assert status == "blocked"
    assert ran == []
    assert "rewritten command needs its own approval" in val["message"]


def test_unbounded_scan_reason_flags_home_and_root_walks():
    from harness.command_preflight import unbounded_scan_reason

    for command in (
        "grep -rn foo ~",
        "grep -r foo $HOME",
        "find / -name x",
        "rg TODO ~",
        "cat x | grep -r y /",
        "ls -R ~",
        "du -h ~",
        "sudo find / -name x",
    ):
        assert unbounded_scan_reason(command), command


def test_unbounded_scan_reason_allows_scoped_or_bounded_scans():
    from harness.command_preflight import unbounded_scan_reason

    for command in (
        "grep -rn foo .",
        "grep -n foo ~/notes.txt",
        "find / -maxdepth 2 -name x",
        "rg TODO src",
        "du -sh ~",
        "ls -la ~",
        "git grep foo",
        "cd ~ && ls",
    ):
        assert unbounded_scan_reason(command) is None, command
