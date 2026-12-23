"""Tests for the built-in terminal PTY manager (stdlib-only)."""
import os
import threading
import time
from unittest.mock import MagicMock, patch

import pytest

from harness import pty_manager
from harness.pty_manager import (
    PTY_AVAILABLE,
    PtyManager,
    PtySession,
    _unix_shell,
    _windows_shell,
    _windows_shell_command,
    clamp_pty_dims,
)

pytestmark_unix = pytest.mark.skipif(os.name == "nt", reason="Unix PTY integration test")
pytestmark_win_e2e = pytest.mark.skipif(os.name != "nt", reason="Windows ConPTY e2e test")
pytestmark_pty = pytest.mark.skipif(not PTY_AVAILABLE, reason="PTY not available on this system")


def _wait_until(predicate, timeout=5.0, interval=0.05):
    """Poll predicate until true or timeout; returns last truthy result or False."""
    deadline = time.time() + timeout
    while time.time() < deadline:
        result = predicate()
        if result:
            return result
        time.sleep(interval)
    return False


def _wait_any_output(session, *, offset=0, timeout=5.0):
    """Wait until session has any new output. Returns (data, offset)."""
    deadline = time.time() + timeout
    data = b""
    while time.time() < deadline:
        data, offset = session.read_since(offset)
        if data:
            return data, offset
        time.sleep(0.05)
    return data, offset


def _wait_output_contains(session, needle, *, offset=0, timeout=5.0):
    """Wait until session output contains needle (bytes or str). Returns (data, offset)."""
    if isinstance(needle, str):
        needle_b = needle.encode("utf-8")
    else:
        needle_b = needle
    needle_lower = needle_b.lower()
    deadline = time.time() + timeout
    data = b""
    while time.time() < deadline:
        data, offset = session.read_since(offset)
        if needle_lower in data.lower():
            return data, offset
        time.sleep(0.05)
    return data, offset


# ---------------------------------------------------------------------------
# Cross-platform unit tests (no real PTY required)
# ---------------------------------------------------------------------------


def test_clamp_pty_dims_rejects_zero_and_junk():
    assert clamp_pty_dims(0, 0) == (80, 24)
    assert clamp_pty_dims(-3, 12) == (80, 12)
    assert clamp_pty_dims(100, 0) == (100, 24)
    assert clamp_pty_dims(40, 12) == (40, 12)
    assert clamp_pty_dims("nope", None) == (80, 24)  # type: ignore[arg-type]
    # JSON ``1e999`` parses to an infinite float: ``int`` raises OverflowError.
    assert clamp_pty_dims(float("inf"), float("-inf")) == (80, 24)  # type: ignore[arg-type]
    assert clamp_pty_dims(float("nan"), 30) == (80, 30)  # type: ignore[arg-type]


class _FakePtySession:
    """In-memory stand-in so manager cap/TTL tests need no real PTY."""

    _n = 0

    def __init__(self, cwd=None, cols=80, rows=24):
        _FakePtySession._n += 1
        self.id = f"fake{_FakePtySession._n}"
        self.cols = cols
        self.rows = rows
        self._cwd = cwd
        self._alive = True
        now = time.time()
        self.created_at = now
        self.last_activity = now

    def alive(self):
        return self._alive

    def kill(self):
        self._alive = False


def test_pty_manager_caps_concurrent_sessions(monkeypatch):
    monkeypatch.setattr(pty_manager, "PtySession", _FakePtySession)
    monkeypatch.setattr(pty_manager, "MAX_PTY_SESSIONS", 3)
    monkeypatch.setattr(pty_manager, "PTY_IDLE_TTL_S", 10_000)
    _FakePtySession._n = 0
    m = PtyManager()
    kept = [m.create() for _ in range(3)]
    assert len(m._sessions) == 3
    newest = m.create()
    assert len(m._sessions) == 3
    assert newest.id in m._sessions
    # Oldest by last_activity was evicted
    assert kept[0].id not in m._sessions
    assert kept[0].alive() is False


def test_pty_manager_reap_expires_idle(monkeypatch):
    monkeypatch.setattr(pty_manager, "PtySession", _FakePtySession)
    monkeypatch.setattr(pty_manager, "MAX_PTY_SESSIONS", 8)
    monkeypatch.setattr(pty_manager, "PTY_IDLE_TTL_S", 30)
    _FakePtySession._n = 0
    m = PtyManager()
    s = m.create()
    s.last_activity = time.time() - 120
    assert s.alive() is True
    m.reap()
    assert m.get(s.id) is None
    assert s.alive() is False


def test_append_output_caps_buffer_at_256kb_and_counts_all_bytes():
    s = object.__new__(PtySession)
    s._buffer = bytearray()
    s._total_output = 0
    s._lock = threading.Lock()
    s._output_ready = threading.Condition(s._lock)
    for _ in range(4):
        s._append_output(b"x" * 100_000)
    assert len(s._buffer) == 262144
    assert s._total_output == 400_000


def test_read_since_offset_clamping():
    s = object.__new__(PtySession)
    s._buffer = bytearray(b"hello")
    s._total_output = 5
    s._lock = threading.Lock()
    s._output_ready = threading.Condition(s._lock)
    data, off = s.read_since(-5)
    assert data == b"hello" and off == 5
    data2, off2 = s.read_since(999)
    assert data2 == b"hello" and off2 == 5
    data3, off3 = s.read_since(2)
    assert data3 == b"llo" and off3 == 5


def test_windows_shell_prefers_pwsh(monkeypatch):
    calls = []

    def fake_which(name):
        calls.append(name)
        if name == "pwsh":
            return r"C:\Program Files\PowerShell\7\pwsh.exe"
        return None

    monkeypatch.setattr(pty_manager.shutil, "which", fake_which)
    assert _windows_shell() == r"C:\Program Files\PowerShell\7\pwsh.exe"
    assert calls[0] == "pwsh"


def test_windows_shell_falls_back_to_comspec(monkeypatch):
    monkeypatch.setattr(pty_manager.shutil, "which", lambda _n: None)
    monkeypatch.setenv("COMSPEC", r"C:\Windows\System32\cmd.exe")
    monkeypatch.setattr(pty_manager.os.path, "isabs", lambda p: p.startswith("C:\\"))
    monkeypatch.setattr(pty_manager.os.path, "isfile", lambda p: p.endswith("cmd.exe"))
    monkeypatch.setattr(pty_manager.os, "access", lambda _p, _m: True)
    assert _windows_shell() == r"C:\Windows\System32\cmd.exe"


@pytest.mark.skipif(os.name != "nt", reason="Windows COMSPEC validation")
def test_windows_shell_rejects_bogus_comspec(monkeypatch):
    monkeypatch.setattr(pty_manager.shutil, "which", lambda _n: None)
    monkeypatch.setenv("COMSPEC", "not-a-shell")
    notes = []
    monkeypatch.setattr(pty_manager, "_diag_note", lambda where, **kw: notes.append((where, kw)))
    assert _windows_shell() == r"C:\Windows\System32\cmd.exe"
    assert notes
    assert notes[0][0] == "pty_manager._windows_shell"


@pytestmark_pty
@pytestmark_unix
def test_the_shell_does_not_get_the_identity_of_another_terminal(monkeypatch, tmp_path):
    shell = tmp_path / "shell"
    shell.write_text("#!/bin/sh\nenv\necho END_OF_ENV\n", encoding="utf-8")
    shell.chmod(0o755)
    monkeypatch.setenv("SHELL", str(shell))
    for name in ("TERM_PROGRAM", "WARP_IS_LOCAL_SHELL_SESSION", "KITTY_WINDOW_ID", "VSCODE_INJECTION"):
        monkeypatch.setenv(name, "other")
    monkeypatch.setenv("VSCODE_GIT_IPC_HANDLE", "kept")
    session = PtySession(cwd=str(tmp_path))
    try:
        assert _wait_until(lambda: b"END_OF_ENV" in session.read_since(0)[0], timeout=30)
        out = session.read_since(0)[0].decode("utf-8", "replace")
    finally:
        session.kill()
    assert "=other" not in out
    assert "VSCODE_GIT_IPC_HANDLE=kept" in out
    assert "TERM=xterm-256color" in out and "COLORTERM=truecolor" in out


@pytest.mark.skipif(os.name == "nt", reason="Unix SHELL validation")
def test_unix_shell_rejects_bogus_shell(monkeypatch):
    monkeypatch.setenv("SHELL", "bash")
    notes = []
    monkeypatch.setattr(pty_manager, "_diag_note", lambda where, **kw: notes.append((where, kw)))
    assert _unix_shell() == "/bin/sh"
    assert notes
    assert notes[0][0] == "pty_manager._unix_shell"


@pytest.mark.skipif(os.name == "nt", reason="Unix SHELL validation")
def test_unix_shell_uses_valid_absolute_shell(monkeypatch, tmp_path):
    shell = tmp_path / "myshell"
    shell.write_text("")
    shell.chmod(0o755)
    monkeypatch.setenv("SHELL", str(shell))
    assert _unix_shell() == str(shell)


def test_windows_shell_command_powershell():
    cmd = _windows_shell_command(r"C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe")
    assert cmd == (
        r'"C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe" '
        r"-NoLogo -NoProfile"
    )


def test_pty_unavailable_raises_clear_error(monkeypatch):
    monkeypatch.setattr(pty_manager, "PTY_AVAILABLE", False)
    with pytest.raises(RuntimeError, match="not available"):
        PtySession()


def _bootstrap_conpty_test_symbols(monkeypatch):
    """Inject minimal ConPTY symbols so kernel32 mocks work on non-Windows CI."""
    import ctypes
    from ctypes import wintypes

    if hasattr(pty_manager, "kernel32") and hasattr(pty_manager, "HPCON"):
        return

    monkeypatch.setattr(pty_manager, "ctypes", ctypes, raising=False)
    monkeypatch.setattr(pty_manager, "wintypes", wintypes, raising=False)
    monkeypatch.setattr(pty_manager, "kernel32", MagicMock(), raising=False)
    monkeypatch.setattr(pty_manager, "INVALID_HANDLE_VALUE", wintypes.HANDLE(-1).value, raising=False)
    monkeypatch.setattr(pty_manager, "PROC_THREAD_ATTRIBUTE_PSEUDOCONSOLE", 0x00020016, raising=False)
    monkeypatch.setattr(pty_manager, "EXTENDED_STARTUPINFO_PRESENT", 0x00080000, raising=False)
    monkeypatch.setattr(pty_manager, "CREATE_UNICODE_ENVIRONMENT", 0x00000400, raising=False)
    monkeypatch.setattr(pty_manager, "CREATE_NO_WINDOW", 0x08000000, raising=False)
    monkeypatch.setattr(pty_manager, "STILL_ACTIVE", 259, raising=False)
    monkeypatch.setattr(pty_manager, "ERROR_BROKEN_PIPE", 109, raising=False)
    monkeypatch.setattr(pty_manager, "HANDLE_FLAG_INHERIT", 0x00000001, raising=False)
    monkeypatch.setattr(pty_manager, "STARTF_USESTDHANDLES", 0x00000100, raising=False)

    class COORD(ctypes.Structure):
        _fields_ = [("X", wintypes.SHORT), ("Y", wintypes.SHORT)]

    class SECURITY_ATTRIBUTES(ctypes.Structure):
        _fields_ = [
            ("nLength", wintypes.DWORD),
            ("lpSecurityDescriptor", wintypes.LPVOID),
            ("bInheritHandle", wintypes.BOOL),
        ]

    class STARTUPINFOW(ctypes.Structure):
        _fields_ = [
            ("cb", wintypes.DWORD),
            ("lpReserved", wintypes.LPWSTR),
            ("lpDesktop", wintypes.LPWSTR),
            ("lpTitle", wintypes.LPWSTR),
            ("dwX", wintypes.DWORD),
            ("dwY", wintypes.DWORD),
            ("dwXSize", wintypes.DWORD),
            ("dwYSize", wintypes.DWORD),
            ("dwXCountChars", wintypes.DWORD),
            ("dwYCountChars", wintypes.DWORD),
            ("dwFillAttribute", wintypes.DWORD),
            ("dwFlags", wintypes.DWORD),
            ("wShowWindow", wintypes.WORD),
            ("cbReserved2", wintypes.WORD),
            ("lpReserved2", ctypes.POINTER(wintypes.BYTE)),
            ("hStdInput", wintypes.HANDLE),
            ("hStdOutput", wintypes.HANDLE),
            ("hStdError", wintypes.HANDLE),
        ]

    class STARTUPINFOEXW(ctypes.Structure):
        _fields_ = [
            ("StartupInfo", STARTUPINFOW),
            ("lpAttributeList", ctypes.c_void_p),
        ]

    class PROCESS_INFORMATION(ctypes.Structure):
        _fields_ = [
            ("hProcess", wintypes.HANDLE),
            ("hThread", wintypes.HANDLE),
            ("dwProcessId", wintypes.DWORD),
            ("dwThreadId", wintypes.DWORD),
        ]

    HPCON = ctypes.c_void_p
    monkeypatch.setattr(pty_manager, "COORD", COORD, raising=False)
    monkeypatch.setattr(pty_manager, "SECURITY_ATTRIBUTES", SECURITY_ATTRIBUTES, raising=False)
    monkeypatch.setattr(pty_manager, "STARTUPINFOW", STARTUPINFOW, raising=False)
    monkeypatch.setattr(pty_manager, "STARTUPINFOEXW", STARTUPINFOEXW, raising=False)
    monkeypatch.setattr(pty_manager, "PROCESS_INFORMATION", PROCESS_INFORMATION, raising=False)
    monkeypatch.setattr(pty_manager, "HPCON", HPCON, raising=False)


def test_conpty_init_calls_kernel32_plumbing(monkeypatch):
    """Mock kernel32 so ConPTY setup can be exercised on any CI runner."""
    _bootstrap_conpty_test_symbols(monkeypatch)
    monkeypatch.setattr(pty_manager.os, "name", "nt")
    monkeypatch.setattr(pty_manager, "PTY_AVAILABLE", True)

    fake_k32 = MagicMock()
    fake_k32.CreatePipe.return_value = True

    def fake_create_pseudo_console(_size, _hin, _hout, _flags, phpc):
        target = getattr(phpc, "_obj", getattr(phpc, "contents", phpc))
        target.value = 0xDEADBEEF
        return 0

    fake_k32.CreatePseudoConsole.side_effect = fake_create_pseudo_console
    fake_k32.InitializeProcThreadAttributeList.return_value = True
    fake_k32.UpdateProcThreadAttribute.return_value = True
    fake_k32.CreateProcessW.return_value = True
    fake_k32.DeleteProcThreadAttributeList.return_value = None
    fake_k32.CloseHandle.return_value = True
    fake_k32.ClosePseudoConsole.return_value = None
    fake_k32.GetLastError.return_value = 0

    read_calls = {"n": 0, "wait": True}

    def _set_dword(arg, value):
        obj = getattr(arg, "contents", None) or getattr(arg, "_obj", arg)
        obj.value = value

    def fake_readfile(_h, buf, _size, nread, _ov):
        if read_calls["n"] == 0:
            data = b"mock output"
            pty_manager.ctypes.memmove(buf, data, len(data))
            _set_dword(nread, len(data))
            read_calls["n"] += 1
            return True
        while read_calls["wait"]:
            time.sleep(0.01)
        _set_dword(nread, 0)
        return False

    fake_k32.ReadFile.side_effect = fake_readfile
    fake_k32.WriteFile.return_value = True

    def fake_exit_code(_h, code):
        _set_dword(code, pty_manager.STILL_ACTIVE)
        return True

    fake_k32.GetExitCodeProcess.side_effect = fake_exit_code
    fake_k32.TerminateProcess.return_value = True
    fake_k32.ResizePseudoConsole.return_value = 0

    captured = {}

    def capture_create_process_with_flags(*args, **_kw):
        captured["creation_flags"] = args[5]
        pi_ref = args[-1]
        pi = getattr(pi_ref, "contents", None) or getattr(pi_ref, "_obj", pi_ref)
        pi.hProcess = 111
        pi.hThread = 222
        pi.dwProcessId = 4242
        return True

    fake_k32.CreateProcessW.side_effect = capture_create_process_with_flags
    monkeypatch.setattr(pty_manager, "kernel32", fake_k32)
    monkeypatch.setattr(pty_manager, "_windows_shell", lambda: r"C:\Windows\System32\cmd.exe")

    s = PtySession(cwd=os.getcwd(), cols=80, rows=24)
    assert s.pid == 4242
    assert fake_k32.CreatePipe.call_count == 2
    fake_k32.CreatePseudoConsole.assert_called_once()
    fake_k32.CreateProcessW.assert_called_once()
    # ConPTY shells must stay console-compatible; CREATE_NO_WINDOW breaks I/O.
    create_no_window = getattr(pty_manager, "CREATE_NO_WINDOW", 0x08000000)
    assert not (captured["creation_flags"] & create_no_window)
    expected = (
        pty_manager.EXTENDED_STARTUPINFO_PRESENT
        | pty_manager.CREATE_UNICODE_ENVIRONMENT
    )
    assert captured["creation_flags"] == expected
    fake_k32.UpdateProcThreadAttribute.assert_called_once()

    time.sleep(0.2)
    data, _off = s.read_since(0)
    assert b"mock output" in data

    s.write("hi")
    fake_k32.WriteFile.assert_called()

    s.resize(30, 100)
    assert s.rows == 30 and s.cols == 100
    fake_k32.ResizePseudoConsole.assert_called_once()

    read_calls["wait"] = False
    s.kill()
    fake_k32.ClosePseudoConsole.assert_called()
    fake_k32.TerminateProcess.assert_called()


# ---------------------------------------------------------------------------
# Unix integration tests
# ---------------------------------------------------------------------------


@pytestmark_unix
@pytestmark_pty
def test_pty_create_write_read_kill():
    m = PtyManager()
    s = m.create(cwd="/tmp", cols=80, rows=24)
    assert s.id
    assert s.alive()
    assert _wait_until(s.alive, timeout=2.0)
    s.write("echo PTY_TEST_$((6*7))\n")
    data, off = _wait_output_contains(s, b"PTY_TEST_42", timeout=5.0)
    out = data.decode("utf-8", "replace")
    assert "PTY_TEST_42" in out
    s.write("printf done\n")
    data2, off2 = _wait_output_contains(s, b"done", offset=off, timeout=3.0)
    assert off2 >= off
    m.kill(s.id)
    assert _wait_until(lambda: not s.alive(), timeout=2.0)
    assert not s.alive()
    assert m.get(s.id) is None


@pytestmark_unix
@pytestmark_pty
def test_pty_resize_does_not_crash():
    m = PtyManager()
    s = m.create(cwd="/tmp")
    s.resize(40, 120)
    assert s.cols == 120 and s.rows == 40
    m.kill(s.id)


@pytestmark_pty
def test_pty_get_missing_returns_none():
    m = PtyManager()
    assert m.get("nonexistent") is None


@pytestmark_unix
@pytestmark_pty
def test_pty_reap_removes_dead_sessions():
    m = PtyManager()
    s = m.create()
    sid = s.id
    assert m.get(sid) is not None
    s.kill()
    assert _wait_until(lambda: not s.alive(), timeout=2.0)
    m.reap()
    assert m.get(sid) is None


@pytestmark_unix
@pytestmark_pty
def test_pty_kill_is_idempotent():
    m = PtyManager()
    s = m.create()
    sid = s.id
    m.kill(sid)
    m.kill(sid)
    m.kill("nonexistent-id")
    assert m.get(sid) is None


@pytestmark_unix
@pytestmark_pty
def test_pty_write_after_kill_is_safe():
    m = PtyManager()
    s = m.create()
    s.kill()
    assert _wait_until(lambda: not s.alive(), timeout=2.0)
    _, offset = s.read_since(0)
    activity = s.last_activity
    assert s.write("echo late\n") == 0
    assert s.read_since(offset) == (b"", offset)
    assert s.last_activity == activity
    assert s.alive() is False


# ---------------------------------------------------------------------------
# Windows ConPTY end-to-end
# ---------------------------------------------------------------------------


@pytestmark_win_e2e
@pytestmark_pty
def test_conpty_zero_dims_clamped_and_alive():
    """FitAddon 0x0 must not fail CreatePseudoConsole on Windows."""
    m = PtyManager()
    s = m.create(cwd=os.getcwd(), cols=0, rows=0)
    try:
        assert s.cols == 80 and s.rows == 24
        assert _wait_until(s.alive, timeout=3.0)
        s.resize(0, 0)
        assert s.cols == 80 and s.rows == 24
        assert s.alive()
    finally:
        m.kill(s.id)


@pytestmark_win_e2e
@pytestmark_pty
def test_conpty_create_write_read_resize_kill(monkeypatch):
    """Use cmd.exe so GH runner pwsh banners cannot starve the read path."""
    cmd = os.environ.get("COMSPEC", r"C:\Windows\System32\cmd.exe")
    monkeypatch.setattr(pty_manager, "_windows_shell", lambda: cmd)

    m = PtyManager()
    cwd = os.getcwd()
    s = m.create(cwd=cwd, cols=80, rows=24)
    try:
        assert s.id
        assert _wait_until(s.alive, timeout=5.0)
        assert s.alive()

        # Writing before the shell paints is the empty-buffer flake seen on
        # windows-latest / Python 3.9 (assert b'hello' in b'').
        boot, offset = _wait_any_output(s, timeout=10.0)
        if not boot:
            buffered, _ = s.read_since(0)
            pytest.fail(
                f"ConPTY produced no shell output before write "
                f"(alive={s.alive()}, buffer_len={len(buffered)})"
            )

        s.write("echo hello\r\n")
        data, _offset = _wait_output_contains(s, b"hello", offset=offset, timeout=10.0)
        assert b"hello" in data.lower(), "expected 'hello' in ConPTY output"

        s.resize(40, 120)
        assert s.cols == 120 and s.rows == 40
    finally:
        m.kill(s.id)

    assert _wait_until(lambda: not s.alive(), timeout=3.0)
    assert not s.alive()
    assert m.get(s.id) is None


@pytest.mark.skipif(os.name == "nt", reason="POSIX child reaping")
def test_killed_terminal_leaves_no_zombie(tmp_path):
    from harness.pty_manager import PtySession
    sess = PtySession(cwd=str(tmp_path))
    pid = sess.pid
    sess.kill()
    with pytest.raises(ChildProcessError):
        os.waitpid(pid, os.WNOHANG)
