"""Hermetic tests for the AUTO-VERIFY module (harness.verify).

No network, no puppetmaster: harness.verify is stdlib-only and imports nothing
heavy. verify.run_project_command is monkeypatched so run_verify never actually spawns a
process. Assertions cover:
  - detect_verify_command picks a scoped tsc for a package.json/webapp repo
  - detect_verify_command picks a python syntax check for a pyproject repo
  - run_verify returns (False, output) on nonzero exit and (True, ...) on zero
  - the changed-file scoping builds the expected commands
  - argv lists run with shell=False; legacy strings keep shell=True

Builders now return argv lists where feasible (py_compile, root-level tsc).
Compound forms (`cd webapp && npx ...`, `make check`) remain shell strings.
Tests that previously asserted string equality / substring membership were
updated to accept either form via _as_text / isinstance checks.
"""
import os
import sys

import pytest

from harness import verify


# ---------------------------------------------------------------------------
# helpers to build tiny fake repos on disk
# ---------------------------------------------------------------------------
def _write(root, relpath, content=""):
    full = os.path.join(root, relpath)
    os.makedirs(os.path.dirname(full), exist_ok=True)
    with open(full, "w", encoding="utf-8") as f:
        f.write(content)
    return full


def _make_web_repo(tmp_path):
    root = str(tmp_path)
    _write(root, "package.json", '{"scripts": {"typecheck": "tsc --noEmit"}}')
    _write(root, "tsconfig.json", "{}")
    _write(root, "src/app.tsx", "export const x = 1;\n")
    return root


def _make_webapp_subdir_repo(tmp_path):
    root = str(tmp_path)
    _write(root, "webapp/package.json", '{"scripts": {"build": "vite build"}}')
    _write(root, "webapp/tsconfig.json", "{}")
    _write(root, "webapp/src/app.tsx", "export const x = 1;\n")
    return root


def _make_python_repo(tmp_path):
    root = str(tmp_path)
    _write(root, "pyproject.toml", "[project]\nname='x'\n")
    _write(root, "tests/test_a.py", "def test_a():\n    assert True\n")
    _write(root, "pkg/mod.py", "VALUE = 1\n")
    return root


def _make_makefile_repo(tmp_path):
    root = str(tmp_path)
    _write(root, "Makefile", "check:\n\techo ok\n\nlint:\n\techo lint\n")
    _write(root, "notes.txt", "hi\n")
    return root


# ---------------------------------------------------------------------------
# detect_verify_command
# ---------------------------------------------------------------------------
def test_detect_picks_tsc_for_package_json_repo(tmp_path):
    root = _make_web_repo(tmp_path)
    cmd = verify.detect_verify_command(root, ["src/app.tsx"])
    assert cmd is not None
    # Root tsconfig -> argv list (shell=False path).
    assert isinstance(cmd, list)
    assert "tsc" in cmd
    assert "--noEmit" in cmd
    assert "-p" in cmd
    assert "tsconfig.json" in cmd


def test_detect_scopes_tsc_to_webapp_subdir_tsconfig(tmp_path):
    root = _make_webapp_subdir_repo(tmp_path)
    cmd = verify.detect_verify_command(root, ["webapp/src/app.tsx"])
    assert cmd is not None
    # Subproject tsconfig stays a compound shell string (`cd && npx`) so Windows
    # .cmd shims and cwd semantics work without changing run_verify's cwd.
    assert isinstance(cmd, str)
    assert "tsc --noEmit" in cmd
    assert cmd.startswith("cd webapp && ")
    assert "-p tsconfig.json" in cmd
    assert os.path.join("webapp", "tsconfig.json") not in cmd


def test_detect_picks_python_syntax_check_for_pyproject_repo(tmp_path):
    root = _make_python_repo(tmp_path)
    cmd = verify.detect_verify_command(root, ["pkg/mod.py"])
    assert cmd is not None
    assert isinstance(cmd, list)
    # FAST syntax check of the CHANGED file, NOT a full pytest.
    assert "py_compile" in cmd
    assert "pkg/mod.py" in cmd
    assert "pytest" not in cmd



def test_detect_makefile_check_target(tmp_path):
    root = _make_makefile_repo(tmp_path)
    cmd = verify.detect_verify_command(root, ["notes.txt"])
    # make stays on the string+shell path (compound make target).
    assert cmd == "make check"



def test_build_scoped_command_ts_without_tsconfig(tmp_path):
    root = str(tmp_path)
    cmd = verify.build_scoped_command(root, ["src/x.tsx"])
    assert cmd is not None
    assert isinstance(cmd, list)
    assert "tsc" in cmd
    assert "--noEmit" in cmd
    assert "src/x.tsx" in cmd



@pytest.mark.skipif(os.name != "nt", reason="Windows path with spaces in argv list")
def test_build_scoped_command_windows_uses_cmdline_quoting(tmp_path):
    """Updated: py_compile now returns an argv list (shell=False), so paths with
    spaces are passed as a single argv token -- no list2cmdline quoting needed.
    Previously this asserted shell-string list2cmdline equality for shell=True.
    """
    root = str(tmp_path)
    spaced = _write(root, "a spaced/b.py", "x = 1\n")
    cmd = verify.build_scoped_command(root, [spaced])
    assert cmd is not None
    assert isinstance(cmd, list)
    assert "py_compile" in cmd
    assert sys.executable == cmd[0]
    assert os.path.join("a spaced", "b.py") in cmd



# ---------------------------------------------------------------------------
# run_verify (run_project_command monkeypatched)
# ---------------------------------------------------------------------------
def test_run_verify_fail_on_nonzero(monkeypatch, tmp_path):
    captured = {}

    def fake_run(command, **kwargs):
        captured["command"] = command
        captured["cwd"] = kwargs.get("cwd")
        captured["timeout"] = kwargs.get("timeout")
        captured["shell"] = kwargs.get("shell")
        return (1, "error: boom\n", "ok")

    monkeypatch.setattr(verify, "run_project_command", fake_run)
    passed, output = verify.run_verify(str(tmp_path), "some check", ["a.py"], timeout=7)
    assert passed is False
    assert "boom" in output
    assert captured["command"] == "some check"
    assert captured["shell"] is True
    assert captured["cwd"] == str(tmp_path)
    assert captured["timeout"] == 7



def test_run_verify_empty_command_is_pass(tmp_path):
    passed, output = verify.run_verify(str(tmp_path), "", ["a.py"])
    assert passed is True
    assert output == ""



def test_run_verify_list_uses_shell_false(monkeypatch, tmp_path):
    """argv list must run with shell=False (path metachar hardening)."""
    captured = {}

    def fake_run(command, **kwargs):
        captured["command"] = command
        captured["shell"] = kwargs.get("shell")
        captured["cwd"] = kwargs.get("cwd")
        captured["timeout"] = kwargs.get("timeout")
        return (0, "ok\n", "ok")

    monkeypatch.setattr(verify, "run_project_command", fake_run)
    argv = [sys.executable, "-m", "py_compile", "a.py"]
    passed, output = verify.run_verify(str(tmp_path), argv, ["a.py"], timeout=9)
    assert passed is True
    assert "ok" in output
    assert captured["command"] == argv
    assert captured["shell"] is False
    assert captured["cwd"] == str(tmp_path)
    assert captured["timeout"] == 9
