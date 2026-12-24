"""Faults that the port to another language found: commands, hooks, terminal, gate."""
from __future__ import annotations

import base64
import io
import json
import os
import shlex
import shutil
import signal
import subprocess
import sys
import threading
import time
from types import SimpleNamespace

import pytest

from harness import child_env, command_jobs, command_live, hooks, os_sandbox, pty_manager, quality_gate, secret_vault
from harness.api import hooks as hooks_api
from harness.api.terminals import TerminalServices, stream_terminal
from harness.command_policy import run_cancellable
from harness.command_store import CommandStore
from harness.project_command import run_project_command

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


def test_the_sandbox_lets_a_command_use_dev_null(seatbelt):
    output, code, _ = seatbelt("echo a > /dev/null && git --version")
    assert code == 0 and "git version" in output, output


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


@pytest.mark.parametrize("damage", ["{", "", "[]", '{"hooks": []}', '{"hooks": {"h1": 5}}'])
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


def test_a_save_of_the_hooks_keeps_what_it_does_not_know(hook_file):
    hook_file.write_text(json.dumps({"note": "mine", "hooks": ["odd", _hook()]}), encoding="utf-8")
    hooks.save_hooks([])
    assert json.loads(hook_file.read_text(encoding="utf-8")) == {"note": "mine", "hooks": ["odd"]}


def test_a_save_of_the_hooks_that_fails_says_so(hook_file, tmp_path, monkeypatch):
    hooks.save_hooks([_hook()])
    before = sorted(os.listdir(tmp_path))

    def full(*args):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(hooks.os, "replace", full)
    services = hooks_api.HooksServices(parse_bool=bool)
    replies = [
        hooks_api.post_hooks_add({"event": "preRun", "command": "true"}),
        hooks_api.post_hooks_update({"id": "h1", "enabled": False}, services),
        hooks_api.post_hooks_remove({"id": "h1"}),
    ]
    assert [code for code, _ in replies] == [500, 500, 500]
    assert all("No space left" in body["error"] for _, body in replies)
    assert sorted(os.listdir(tmp_path)) == before


def test_the_reply_for_a_hook_hides_its_secret(hook_file):
    code, added = hooks_api.post_hooks_add(
        {"event": "preRun", "command": "curl 'https://x.test/?token=hush-hush-1'"})
    assert code == 200 and "hush-hush-1" not in json.dumps(added)
    code, changed = hooks_api.post_hooks_update(
        {"id": added["id"], "enabled": False}, hooks_api.HooksServices(parse_bool=bool))
    assert code == 200 and "hush-hush-1" not in json.dumps(changed)
    assert "hush-hush-1" in hook_file.read_text(encoding="utf-8")


def test_a_hook_with_no_id_does_not_block_the_others(hook_file):
    odd = {"event": "preRun", "command": ["true"], "enabled": True}
    hooks.save_hooks([odd, _hook()])
    services = hooks_api.HooksServices(parse_bool=bool)
    assert hooks_api.post_hooks_update({"id": "h1", "enabled": False}, services)[0] == 200
    assert hooks_api.post_hooks_remove({"id": "h1"})[0] == 200
    assert hooks.get_hooks() == [odd]


@posix
def test_a_program_that_a_hook_leaves_behind_does_not_hold_the_turn(hook_file, monkeypatch):
    monkeypatch.setattr(hooks, "_HOOK_TIMEOUT", 10)
    hooks.save_hooks([_hook(command=["/bin/sh", "-c", "sleep 20 &"])])
    assert hooks.run_hooks("preRun", {}) == [{"id": "h1", "status": "executed"}]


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


def test_the_output_of_a_check_has_no_submitted_secret(secret, tmp_path):
    command = _python("import os; print(os.environ['PYPI_TOKEN'])")
    assert run_project_command(command, shell=True, cwd=str(tmp_path), timeout=30)[1].strip() == "REDACTED"
    assert quality_gate.run_shell_gate(str(tmp_path), command) == (True, "REDACTED")


def test_output_in_any_parts_loses_each_secret_and_nothing_else(secret):
    text = f"p pypi pypi-hush {SECRET}{SECRET} pypi-hush-012345678 {SECRET[:-1]}"
    want = text.replace(SECRET, "REDACTED")
    for size in range(1, len(text) + 1):
        mask = child_env.SubmittedSecretMask()
        parts = [mask.feed(text[i:i + size]) for i in range(0, len(text), size)]
        assert "".join(parts) + mask.finish() == want


def test_a_secret_that_starts_another_one_leaves_no_rest(secret):
    # The first paste was cut, so the vault knows both values.
    short = SECRET[:12]
    secret_vault.put_secret("s1", "pypi", "token", short)
    # The end of this one is also its start.
    secret_vault.put_secret("s1", "pypi", "token", "abab-cdcd-abab")
    text = f"{SECRET} {short} {short}x {short}{SECRET} abab-cdcd-abab abab-cdcd-abab-cdcd-abab {short}"
    want = "REDACTED REDACTED REDACTEDx REDACTEDREDACTED REDACTED REDACTED-cdcd-abab REDACTED"
    assert secret_vault.mask_secret_values(text) == want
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
def test_a_closed_terminal_lets_the_shell_end_by_itself(tmp_path, monkeypatch):
    # A busy test machine must not decide the result.
    monkeypatch.setattr(pty_manager, "_HANGUP_GRACE_S", 30.0, raising=False)
    session = _shell(tmp_path, monkeypatch,
                     "trap 'echo saved > history; exit' HUP\necho READY\nwhile :; do sleep 0.02; done\n")
    assert _wait(lambda: b"READY" in session.read_since(0)[0])
    session.kill()
    assert (tmp_path / "history").read_text(encoding="utf-8") == "saved\n"
    assert not _runs(session.pid)


@terminal
def test_a_shell_gets_the_signals_that_the_app_ignores(tmp_path, monkeypatch):
    # nohup starts the app with SIGHUP ignored, and a script starts it with SIGINT ignored.
    names = ["HUP", "INT", "QUIT", "PIPE"]
    script = "".join(f"trap 'echo {name} >> got' {name}\nkill -{name} $$\n" for name in names)
    before = {name: signal.signal(getattr(signal, f"SIG{name}"), signal.SIG_IGN) for name in names}
    try:
        sessions = []
        # The server opens a terminal in the thread of a request.
        opener = threading.Thread(
            target=lambda: sessions.append(_shell(tmp_path, monkeypatch, script + "echo READY\nexec sleep 30\n")))
        opener.start()
        opener.join()
    finally:
        for name, action in before.items():
            signal.signal(getattr(signal, f"SIG{name}"), action)
    try:
        assert _wait(lambda: b"READY" in sessions[0].read_since(0)[0])
        assert (tmp_path / "got").read_text(encoding="utf-8").split() == names
    finally:
        sessions[0].kill()


@terminal
def test_a_shell_that_ignores_the_hangup_still_ends(tmp_path, monkeypatch):
    monkeypatch.setattr(pty_manager, "_HANGUP_GRACE_S", 0.2, raising=False)
    session = _shell(tmp_path, monkeypatch, "trap '' HUP\necho READY\nwhile :; do sleep 0.02; done\n")
    assert _wait(lambda: b"READY" in session.read_since(0)[0])
    pid = session.pid
    session.kill()
    assert not _runs(pid)


@terminal
@pytest.mark.skipif(shutil.which("zsh") is None, reason="zsh is not installed")
def test_a_closed_terminal_ends_the_jobs_of_zsh(tmp_path, monkeypatch):
    monkeypatch.setattr(pty_manager, "_HANGUP_GRACE_S", 30.0, raising=False)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("ZDOTDIR", str(tmp_path))
    (tmp_path / ".zshrc").write_text("", encoding="utf-8")
    monkeypatch.setenv("SHELL", shutil.which("zsh"))
    session = pty_manager.PtySession(cwd=str(tmp_path))
    job = tmp_path / "job"
    session.write("sleep 60 & echo $! > job\n")
    assert _wait(lambda: job.exists() and job.read_text(encoding="utf-8").strip())
    time.sleep(0.3)
    session.kill()
    pid = int(job.read_text(encoding="utf-8"))
    try:
        assert _wait(lambda: not _runs(pid), 5)
    finally:
        if _runs(pid):
            os.kill(pid, 9)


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


class _SlowClient(io.BytesIO):
    """Takes output, but slower than a shell writes it."""

    def write(self, data):
        time.sleep(0.03)
        return super().write(data)


@pytest.mark.parametrize("why", ["idle", "too many"])
def test_a_shell_that_ends_slowly_does_not_hold_the_other_terminals(monkeypatch, why):
    ending, go_on = threading.Event(), threading.Event()

    class Shell:
        def __init__(self, **_):
            self.id = str(id(self))
            self.last_activity = time.time()

        def alive(self):
            return True

        def kill(self):
            ending.set()
            go_on.wait(30)

    monkeypatch.setattr(pty_manager, "PtySession", Shell)
    monkeypatch.setattr(pty_manager, "MAX_PTY_SESSIONS", 2)
    manager = pty_manager.PtyManager()
    slow, other = manager.create(), manager.create()
    slow.last_activity -= 2 * pty_manager.PTY_IDLE_TTL_S if why == "idle" else 1
    work = threading.Thread(target=manager.reap if why == "idle" else manager.create, daemon=True)
    work.start()
    try:
        assert ending.wait(10)
        found = []
        reader = threading.Thread(target=lambda: found.append(manager.get(other.id)), daemon=True)
        reader.start()
        reader.join(5)
        assert found == [other] and manager.get(slow.id) is None
    finally:
        go_on.set()
        work.join(10)


def _stream(session, out):
    handler = SimpleNamespace(wfile=out, send_response=lambda *a: None, send_header=lambda *a: None,
                              _cors=lambda: None, end_headers=lambda: None)
    stream_terminal(handler, "t", TerminalServices(None, SimpleNamespace(get=lambda sid: session)))


@terminal
def test_a_terminal_client_gets_all_of_fast_output(tmp_path, monkeypatch):
    monkeypatch.setattr(pty_manager, "_CLIENT_STALL_S", 30.0, raising=False)
    # A pipe gives output faster than a pseudo-terminal of a Mac.
    shell = subprocess.Popen(["/bin/sh", "-c", "sleep 0.3; yes 2>/dev/null | head -c 9000000; echo THE_END"],
                             stdout=subprocess.PIPE)
    monkeypatch.setattr(pty_manager.pty, "fork", lambda: (shell.pid, os.dup(shell.stdout.fileno())))
    session = pty_manager.PtySession(cwd=str(tmp_path))
    outs = [_SlowClient(), io.BytesIO()]
    clients = [threading.Thread(target=_stream, args=(session, out), daemon=True) for out in outs]
    try:
        for client in clients:
            client.start()
        for client in clients:
            client.join(60)
            assert not client.is_alive()
    finally:
        session.kill()
        shell.stdout.close()
        shell.wait()
    for out in outs:
        events = [json.loads(line[6:]) for line in out.getvalue().decode().split("\n\n") if line]
        assert not [e for e in events if e["kind"] == "gap"]
        text = b"".join(base64.b64decode(e["b64"]) for e in events if e["kind"] == "data")
        assert text == b"y\n" * 4500000 + b"THE_END\n"


@terminal
def test_a_client_that_takes_nothing_does_not_stop_the_shell(tmp_path, monkeypatch):
    monkeypatch.setattr(pty_manager, "_CLIENT_STALL_S", 0.5, raising=False)
    session = _shell(tmp_path, monkeypatch, "sleep 0.2\nyes | head -c 1000000\ntouch done\nsleep 30\n")
    try:
        session.read_output(0)
        assert _wait((tmp_path / "done").exists)
    finally:
        session.kill()


def test_the_shell_of_the_user_gets_no_key_of_the_app(monkeypatch):
    monkeypatch.setenv("HARNESS_TOKEN", "app")
    monkeypatch.setenv("OPENROUTER_API_KEY", "key")
    monkeypatch.setenv("GH_TOKEN", "own")
    env = pty_manager._shell_env()
    assert "HARNESS_TOKEN" not in env and "OPENROUTER_API_KEY" not in env
    assert env["GH_TOKEN"] == "own" and env["TERM"] == "xterm-256color"


def test_a_terminal_limit_that_is_no_number_does_not_stop_the_start():
    env = {**os.environ, "HARNESS_MAX_PTY_SESSIONS": "x", "HARNESS_PTY_IDLE_TTL_S": "1h"}
    done = subprocess.run(
        [sys.executable, "-c", "from harness import pty_manager as p; print(p.MAX_PTY_SESSIONS, p.PTY_IDLE_TTL_S)"],
        env=env, capture_output=True, text=True, timeout=60)
    assert done.stdout.split() == ["8", "3600"], done.stderr


# --- command menu ---------------------------------------------------------

def test_a_dollar_number_in_the_words_of_the_user_stays(tmp_path):
    (tmp_path / "pay.md").write_text("description: x\npay $ARGUMENTS now, first $1", encoding="utf-8")
    store = CommandStore(global_dir=str(tmp_path))
    assert store.render("pay", "$5 to Ann") == "pay $5 to Ann now, first $5"


def test_two_files_for_one_command_do_not_depend_on_the_disk(tmp_path, monkeypatch):
    from pathlib import Path

    for name in ("a b.md", "a-b.md"):
        (tmp_path / name).write_text(name, encoding="utf-8")
    store = CommandStore(global_dir=str(tmp_path))
    names = sorted(tmp_path.glob("*.md"))
    for order in (names, names[::-1]):
        monkeypatch.setattr(Path, "glob", lambda self, pattern, order=order: iter(order))
        assert store.get("a-b").body == "a-b.md"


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
