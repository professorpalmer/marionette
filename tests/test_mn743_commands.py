"""Faults that the port to another language found: commands, hooks, terminal, gate."""
from __future__ import annotations

import json
import os
import shlex
import subprocess
import sys
import threading
import time
from types import SimpleNamespace

import pytest

from harness import child_env, command_jobs, command_live, hooks, os_sandbox, pty_manager, quality_gate, secret_vault
from harness.api import hooks as hooks_api
from harness.command_policy import run_cancellable
from harness.command_store import CommandStore

posix = pytest.mark.skipif(os.name != "posix", reason="POSIX shell")
terminal = pytest.mark.skipif(os.name != "posix" or not pty_manager.PTY_AVAILABLE, reason="Unix PTY")
SECRET = "pypi-hush-0123456789"


def _wait(check, timeout=15.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if check():
            return True
        time.sleep(0.02)
    return False


def _python(code):
    argv = [sys.executable, "-c", code]
    return subprocess.list2cmdline(argv) if os.name == "nt" else shlex.join(argv)


def _runs(pid):
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return True


# --- sandbox --------------------------------------------------------------

@pytest.fixture
def seatbelt(tmp_path, monkeypatch):
    if sys.platform != "darwin" or not os_sandbox._probe_macos_sandbox_exec():
        pytest.skip("sandbox-exec does not work here")
    monkeypatch.setenv("HARNESS_OS_SANDBOX", "required")
    monkeypatch.setenv("HARNESS_STATE_DIR", str(tmp_path / "state"))
    os_sandbox.reset_probe_cache()
    work = tmp_path / "work"
    work.mkdir()
    yield lambda command: run_cancellable(command, cwd=str(work), timeout=30)
    os_sandbox.reset_probe_cache()



def test_the_sandbox_lets_a_command_end_its_child_and_nothing_else(seatbelt, tmp_path):
    output, code, _ = seatbelt("sleep 30 & kill $! && echo ended")
    assert code == 0 and "ended" in output, output
    other = subprocess.Popen(["sleep", "30"])
    try:
        output, code, _ = seatbelt(f"kill {other.pid}")
        assert code != 0 and other.poll() is None, output
    finally:
        other.kill()
        other.wait()
    _, code, _ = seatbelt(f"echo a > '{tmp_path}/outside'")
    assert code != 0 and not (tmp_path / "outside").exists()


# --- hooks ----------------------------------------------------------------

@pytest.fixture
def hook_file(tmp_path, monkeypatch):
    path = tmp_path / "hooks.json"
    monkeypatch.setattr(hooks, "_HOOKS_JSON", str(path))
    return path


def _hook(**fields):
    return {"id": "h1", "event": "preRun", "command": [sys.executable, "-c", "pass"], "enabled": True, **fields}


@pytest.mark.parametrize("damage", ["{", '{"hooks": []}'])
def test_a_damaged_trust_file_trusts_no_hook(hook_file, tmp_path, damage):
    hooks.save_hooks([_hook()])
    assert hooks.run_hooks("preRun", {}) == [{"id": "h1", "status": "executed"}]
    trust = tmp_path / "hook_trust.json"
    trust.write_text(damage, encoding="utf-8")
    assert hooks.run_hooks("preRun", {}) == [{"id": "h1", "status": "unknown"}]
    assert trust.read_text(encoding="utf-8") == damage
    hooks.save_hooks(hooks.get_hooks())
    assert hooks.run_hooks("preRun", {}) == [{"id": "h1", "status": "executed"}]


def test_a_hook_from_before_the_trust_file_still_runs(hook_file):
    hook_file.write_text(json.dumps({"hooks": [_hook()]}), encoding="utf-8")
    assert hooks.run_hooks("preRun", {}) == [{"id": "h1", "status": "executed"}]



def test_a_hook_with_no_id_does_not_block_the_others(hook_file):
    odd = {"event": "preRun", "command": ["true"], "enabled": True}
    hooks.save_hooks([odd, _hook()])
    services = hooks_api.HooksServices(parse_bool=bool)
    assert hooks_api.post_hooks_update({"id": "h1", "enabled": False}, services)[0] == 200
    assert hooks_api.post_hooks_remove({"id": "h1"})[0] == 200
    assert hooks.get_hooks() == [odd]



# --- secrets that the user gives ------------------------------------------

@pytest.fixture
def secret(tmp_path, monkeypatch):
    monkeypatch.setenv("HARNESS_STATE_DIR", str(tmp_path / "vault"))
    for name in ("PYPI_TOKEN", "TWINE_PASSWORD", "TWINE_USERNAME"):
        monkeypatch.setenv(name, "")
    secret_vault.put_secret("s1", "pypi", "token", SECRET)
    return SECRET


def test_command_output_has_no_submitted_secret(secret, tmp_path):
    # In one write, and in two writes with a pause between them.
    command = _python(
        "import os, sys, time; s = os.environ['PYPI_TOKEN']; print('a', s, os.environ['TWINE_USERNAME']); "
        "sys.stdout.write('b ' + s[:7]); sys.stdout.flush(); time.sleep(0.5); print(s[7:], 'c'); print('end', s[:3])")
    live = command_live.LiveCommand(
        "j1", session_id="s1", action_id="a1", command_preview="", cwd="",
        mode=command_live.BACKGROUND, cancel_event=threading.Event(), timeout=30)
    output, code, _ = run_cancellable(command, cwd=str(tmp_path), timeout=30, live=live)
    assert (code, output) == (0, "a REDACTED __token__\nb REDACTED c\nend pyp\n")
    assert live.read(0)["text"] == output



def test_output_in_any_parts_loses_each_secret_and_nothing_else(secret):
    text = f"p pypi pypi-hush {SECRET}{SECRET} pypi-hush-012345678 {SECRET[:-1]}"
    want = text.replace(SECRET, "REDACTED")
    for size in range(1, len(text) + 1):
        mask = child_env.SubmittedSecretMask()
        parts = [mask.feed(text[i:i + size]) for i in range(0, len(text), size)]
        assert "".join(parts) + mask.finish() == want



# --- terminal -------------------------------------------------------------

def _shell(tmp_path, monkeypatch, script):
    path = tmp_path / "shell"
    path.write_text("#!/bin/sh\n" + script, encoding="utf-8")
    path.chmod(0o755)
    monkeypatch.setenv("SHELL", str(path))
    return pty_manager.PtySession(cwd=str(tmp_path))



@terminal
def test_a_shell_that_ignores_the_hangup_still_ends(tmp_path, monkeypatch):
    monkeypatch.setattr(pty_manager, "_HANGUP_GRACE_S", 0.2, raising=False)
    session = _shell(tmp_path, monkeypatch, "trap '' HUP\necho READY\nwhile :; do sleep 0.02; done\n")
    assert _wait(lambda: b"READY" in session.read_since(0)[0])
    pid = session.pid
    session.kill()
    assert not _runs(pid)



@terminal
def test_a_second_kill_does_not_close_a_file_of_another(tmp_path, monkeypatch):
    session = _shell(tmp_path, monkeypatch, "echo READY\nsleep 30\n")
    number = session.fd
    session.kill()
    session._reader.join(5)
    source = os.open(os.devnull, os.O_RDONLY)
    try:
        if source != number:
            os.dup2(source, number)
        session.kill()
        os.fstat(number)
    finally:
        for fd in {source, number}:
            os.close(fd)



def test_the_shell_of_the_user_gets_no_key_of_the_app(monkeypatch):
    monkeypatch.setenv("HARNESS_TOKEN", "app")
    monkeypatch.setenv("OPENROUTER_API_KEY", "key")
    monkeypatch.setenv("GH_TOKEN", "own")
    env = pty_manager._shell_env()
    assert "HARNESS_TOKEN" not in env and "OPENROUTER_API_KEY" not in env
    assert env["GH_TOKEN"] == "own" and env["TERM"] == "xterm-256color"



# --- command menu ---------------------------------------------------------

def test_a_dollar_number_in_the_words_of_the_user_stays(tmp_path):
    (tmp_path / "pay.md").write_text("description: x\npay $ARGUMENTS now, first $1", encoding="utf-8")
    store = CommandStore(global_dir=str(tmp_path))
    assert store.render("pay", "$5 to Ann") == "pay $5 to Ann now, first $5"



# --- commands of two sessions ---------------------------------------------

def test_a_stop_finds_the_command_of_each_session_with_the_same_call_id():
    def register(job_id, **row):
        return {"id": job_id, **row}

    act = SimpleNamespace(command="sleep 9", note="")
    ids = [
        command_jobs.register_foreground_command_job(
            SimpleNamespace(harness_session_id=sid, config=SimpleNamespace(repo="/r"), _register_command_job=register),
            act, "call_1")
        for sid in ("one", "two")
    ]
    try:
        lives = [
            command_live.register(command_live.LiveCommand(
                job_id, session_id=sid, action_id="call_1", command_preview="", cwd="",
                mode=command_live.BACKGROUND, cancel_event=threading.Event(), timeout=None))
            for job_id, sid in zip(ids, ("one", "two"))
        ]
        assert command_live.stop_session_commands("one") == 1
        assert [live.cancel_event().is_set() for live in lives] == [True, False]
    finally:
        command_live.clear_for_tests()


# --- quality gate ---------------------------------------------------------

@posix
def test_a_late_gate_ends_with_all_its_programs(tmp_path):
    started = time.monotonic()
    ok, output = quality_gate.run_shell_gate(str(tmp_path), "sleep 60 & echo $! > job; wait; true", timeout=4)
    assert (ok, output) == (False, "quality gate timed out")
    assert time.monotonic() - started < 30
    pid = int((tmp_path / "job").read_text(encoding="utf-8"))
    assert _wait(lambda: not _runs(pid), 5)


def test_a_stop_ends_the_gate_and_asks_for_no_more_work(tmp_path):
    cancel = threading.Event()
    session = SimpleNamespace(
        config=SimpleNamespace(repo=str(tmp_path), quality_gate_cmds=_python(
            "import pathlib, time; pathlib.Path('ran').touch(); time.sleep(20)")),
        _cancel=cancel)
    threading.Thread(target=lambda: (_wait((tmp_path / "ran").exists), cancel.set()), daemon=True).start()
    started = time.monotonic()
    assert quality_gate.maybe_run_quality_gates(session, auto_mode=False) is None
    assert time.monotonic() - started < 15
    assert session._quality_gate.state == quality_gate.QualityGateState()
    # The next turn is judged as before.
    cancel.clear()
    session._quality_gate.cmds = [_python("raise SystemExit(1)")]
    assert quality_gate.maybe_run_quality_gates(session, auto_mode=False).outcome == "failed"
