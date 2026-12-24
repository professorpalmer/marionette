"""Built-in terminal: a stdlib-only PTY manager.

Spawns the user's shell in a pseudo-terminal, runs it in the workspace repo,
and exposes read/write/resize. No native deps (no node-pty) -- pure Python stdlib,
matching the harness's portable ethos. The HTTP server streams output over SSE and feeds
input via POST. Sessions are keyed by id; output is buffered so a late SSE subscriber
still catches up.

On Unix: os.openpty / pty.fork with select/fcntl/termios.
On Windows: ConPTY via ctypes (CreatePseudoConsole, kernel32 pipes/process APIs).
"""
from __future__ import annotations

import os
import ntpath
import shutil
import struct
import threading
import time
import uuid
from typing import Dict, List, Mapping, Optional, Tuple

from harness.child_env import model_child_env
from harness.diag import note as _diag_note
from harness.offload_policy import _env_int

# Concurrent interactive terminals are rare (one dock pane). Cap + idle TTL
# bound leaks when a client opens sessions without an explicit kill.
MAX_PTY_SESSIONS = max(1, _env_int("HARNESS_MAX_PTY_SESSIONS", 8))
PTY_IDLE_TTL_S = max(60, _env_int("HARNESS_PTY_IDLE_TTL_S", 3600))

# ---------------------------------------------------------------------------
# Platform availability
# ---------------------------------------------------------------------------

if os.name == "nt":
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.windll.kernel32

    _CONPTY_AVAILABLE = hasattr(kernel32, "CreatePseudoConsole")
    PTY_AVAILABLE = _CONPTY_AVAILABLE

    if _CONPTY_AVAILABLE:
        # Constants
        INVALID_HANDLE_VALUE = wintypes.HANDLE(-1).value
        PROC_THREAD_ATTRIBUTE_PSEUDOCONSOLE = 0x00020016
        EXTENDED_STARTUPINFO_PRESENT = 0x00080000
        CREATE_UNICODE_ENVIRONMENT = 0x00000400
        STARTF_USESTDHANDLES = 0x00000100
        STILL_ACTIVE = 259
        ERROR_BROKEN_PIPE = 109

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

        kernel32.CreatePipe.argtypes = [
            ctypes.POINTER(wintypes.HANDLE),
            ctypes.POINTER(wintypes.HANDLE),
            ctypes.POINTER(SECURITY_ATTRIBUTES),
            wintypes.DWORD,
        ]
        kernel32.CreatePipe.restype = wintypes.BOOL

        kernel32.CreatePseudoConsole.argtypes = [
            COORD,
            wintypes.HANDLE,
            wintypes.HANDLE,
            wintypes.DWORD,
            ctypes.POINTER(HPCON),
        ]
        kernel32.CreatePseudoConsole.restype = ctypes.c_long

        kernel32.ResizePseudoConsole.argtypes = [HPCON, COORD]
        kernel32.ResizePseudoConsole.restype = ctypes.c_long

        kernel32.ClosePseudoConsole.argtypes = [HPCON]
        kernel32.ClosePseudoConsole.restype = None

        kernel32.InitializeProcThreadAttributeList.argtypes = [
            ctypes.c_void_p,
            wintypes.DWORD,
            wintypes.DWORD,
            ctypes.POINTER(ctypes.c_size_t),
        ]
        kernel32.InitializeProcThreadAttributeList.restype = wintypes.BOOL

        kernel32.UpdateProcThreadAttribute.argtypes = [
            ctypes.c_void_p,
            wintypes.DWORD,
            ctypes.c_size_t,
            ctypes.c_void_p,
            ctypes.c_size_t,
            ctypes.c_void_p,
            ctypes.POINTER(ctypes.c_size_t),
        ]
        kernel32.UpdateProcThreadAttribute.restype = wintypes.BOOL

        kernel32.DeleteProcThreadAttributeList.argtypes = [ctypes.c_void_p]
        kernel32.DeleteProcThreadAttributeList.restype = None

        kernel32.ReadFile.argtypes = [
            wintypes.HANDLE,
            wintypes.LPVOID,
            wintypes.DWORD,
            ctypes.POINTER(wintypes.DWORD),
            wintypes.LPVOID,
        ]
        kernel32.ReadFile.restype = wintypes.BOOL

        kernel32.WriteFile.argtypes = [
            wintypes.HANDLE,
            wintypes.LPCVOID,
            wintypes.DWORD,
            ctypes.POINTER(wintypes.DWORD),
            wintypes.LPVOID,
        ]
        kernel32.WriteFile.restype = wintypes.BOOL

        kernel32.GetExitCodeProcess.argtypes = [
            wintypes.HANDLE,
            ctypes.POINTER(wintypes.DWORD),
        ]
        kernel32.GetExitCodeProcess.restype = wintypes.BOOL

        kernel32.TerminateProcess.argtypes = [wintypes.HANDLE, wintypes.UINT]
        kernel32.TerminateProcess.restype = wintypes.BOOL

        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel32.CloseHandle.restype = wintypes.BOOL

        kernel32.GetLastError.argtypes = []
        kernel32.GetLastError.restype = wintypes.DWORD

else:
    import select
    import signal

    try:
        import pty
        import fcntl
        import termios

        PTY_AVAILABLE = True
    except ImportError:
        pty = fcntl = termios = None
        PTY_AVAILABLE = False


# ---------------------------------------------------------------------------
# Shared helpers
# ---------------------------------------------------------------------------

_BUFFER_CAP = 262144
# The shell waits for a client that is this many bytes behind. The rest of the
# buffer takes the next read.
_CLIENT_LAG = _BUFFER_CAP // 2
# A client that took nothing for this time does not hold the shell. A quiet
# stream reads one time per second, so this must be longer.
_CLIENT_STALL_S = 2.0
# zsh writes its history and ends its jobs in this time after SIGHUP. On a busy
# machine that can take more than a second. Only a shell that ignores SIGHUP
# uses all of it.
_HANGUP_GRACE_S = 3.0


# These variables name the terminal that started the app. A shell that gets them
# writes the escape sequences of that terminal. VSCODE_GIT_* stays, because an
# inherited GIT_ASKPASS reads it. List from OpenCode (MIT), anomalyco/opencode#68017.
_TERMINAL_IDENTITY_NAMES = frozenset({
    "TERM_PROGRAM", "TERM_PROGRAM_VERSION", "LC_TERMINAL", "LC_TERMINAL_VERSION",
    "WT_SESSION", "VSCODE_INJECTION", "VSCODE_SHELL_INTEGRATION", "VSCODE_NONCE",
})
_TERMINAL_IDENTITY_PREFIXES = ("WARP_", "ITERM_", "KITTY_", "KONSOLE_", "WEZTERM_", "GHOSTTY_")


def _shell_env() -> Dict[str, str]:
    """The environment of a terminal shell: ours with no key of the app, and
    with the identity of this terminal. A login shell sets the user's own keys."""
    env = {
        name: value for name, value in model_child_env().items()
        if name not in _TERMINAL_IDENTITY_NAMES and not name.startswith(_TERMINAL_IDENTITY_PREFIXES)
    }
    env["TERM"] = "xterm-256color"
    env["COLORTERM"] = "truecolor"
    return env


def _resolve_cwd(cwd: Optional[str]) -> str:
    if cwd and os.path.isdir(cwd):
        return cwd
    return os.path.expanduser("~")


def clamp_pty_dims(
    cols: int,
    rows: int,
    *,
    default_cols: int = 80,
    default_rows: int = 24,
) -> tuple:
    """Return ConPTY-safe (cols, rows).

    Windows ``CreatePseudoConsole`` / ``ResizePseudoConsole`` reject a zero
    dimension (HRESULT ``E_INVALIDARG``). The xterm FitAddon can report 0x0
    before the terminal host has layout (collapsed dock, first paint), so
    callers must clamp before spawn/resize.
    """
    try:
        c = int(cols)
    except (TypeError, ValueError, OverflowError):
        c = default_cols
    try:
        r = int(rows)
    except (TypeError, ValueError, OverflowError):
        r = default_rows
    if c < 1:
        c = default_cols
    if r < 1:
        r = default_rows
    return c, r


def _default_shell() -> str:
    if os.name == "nt":
        return r"C:\Windows\System32\cmd.exe"
    return "/bin/sh"


def _shell_path_is_usable(path: str | None) -> bool:
    """True when *path* is an absolute path to an existing executable file."""
    return bool(path) and os.path.isabs(path) and os.path.isfile(path) and os.access(path, os.X_OK)


def _validated_env_shell(env_var: str, *, where: str) -> str | None:
    """Return *env_var*'s value when it is a trusted shell path, else None."""
    candidate = os.environ.get(env_var, "")
    if _shell_path_is_usable(candidate):
        return candidate
    if candidate:
        _diag_note(
            where,
            msg=f"invalid {env_var}={candidate!r}, falling back to platform default",
        )
    return None


def _windows_shell() -> str:
    """Prefer pwsh.exe, then powershell.exe, then cmd.exe / COMSPEC."""
    for name in ("pwsh", "pwsh.exe", "powershell.exe", "cmd.exe"):
        found = shutil.which(name)
        if found:
            return found
    comspec = _validated_env_shell("COMSPEC", where="pty_manager._windows_shell")
    if comspec:
        return comspec
    return _default_shell()


def _unix_shell() -> str:
    """Return a trusted interactive shell for Unix PTY sessions."""
    shell = _validated_env_shell("SHELL", where="pty_manager._unix_shell")
    return shell or _default_shell()


def _windows_shell_command(shell: str) -> str:
    """Build a CreateProcessW command line for an interactive shell.

    PowerShell gets ``-NoProfile`` so a broken user profile cannot exit the
    ConPTY session before the first prompt (empty pane + stream closed).
    """
    base = ntpath.basename(shell).lower()
    if base in ("pwsh.exe", "powershell.exe"):
        return f'"{shell}" -NoLogo -NoProfile'
    return f'"{shell}"'


def _windows_env_block(env: dict) -> ctypes.Array:
    """Double-null-terminated UTF-16 environment block for CreateProcessW."""
    parts = [f"{key}={value}\0" for key, value in sorted(env.items())]
    blob = "".join(parts) + "\0"
    return ctypes.create_unicode_buffer(blob)


def _close_win_handle(handle) -> None:
    if handle and handle != INVALID_HANDLE_VALUE:
        try:
            kernel32.CloseHandle(handle)
        except Exception:
            pass


def _win_check(result, msg: str) -> None:
    if not result:
        err = kernel32.GetLastError()
        raise OSError(err, msg)


# ---------------------------------------------------------------------------
# PtySession -- single public class, platform-specific internals
# ---------------------------------------------------------------------------


class PtySession:
    """Pseudo-terminal session with a unified API on Unix and Windows."""

    # Thread of a client -> (offset that it asked for, time). Replaced, never changed.
    _clients: Mapping[int, Tuple[int, float]] = {}

    def __init__(self, cwd: str = None, cols: int = 80, rows: int = 24):
        if not PTY_AVAILABLE:
            if os.name == "nt":
                raise RuntimeError(
                    "The built-in terminal requires Windows 10 1809+ ConPTY "
                    "(CreatePseudoConsole) and is not available on this system."
                )
            raise RuntimeError(
                "The built-in terminal requires a Unix PTY and is not available "
                "on this platform."
            )
        self.id = uuid.uuid4().hex[:12]
        cols, rows = clamp_pty_dims(cols, rows)
        self.cols = cols
        self.rows = rows
        self._buffer = bytearray()
        self._total_output = 0
        self._lock = threading.Lock()
        self._output_ready = threading.Condition(self._lock)
        self._alive = True
        self._exited = False
        now = time.time()
        self.created_at = now
        self.last_activity = now
        self._cwd = _resolve_cwd(cwd)
        if os.name == "nt":
            self._init_conpty(cols, rows)
        else:
            self._init_unix(cols, rows)

    # ----- Unix -------------------------------------------------------------

    def _init_unix(self, cols: int, rows: int) -> None:
        shell = _unix_shell()
        env = _shell_env()
        self.pid, self.fd = pty.fork()
        if self.pid == 0:
            try:
                os.chdir(self._cwd)
            except Exception:
                pass
            try:
                # Python ignores SIGPIPE, and nohup ignores SIGHUP. A shell
                # keeps that and cannot trap them.
                for sig in (signal.SIGHUP, signal.SIGINT, signal.SIGQUIT, signal.SIGPIPE):
                    signal.signal(sig, signal.SIG_DFL)
                os.execvpe(shell, [shell, "-l"], env)
            except Exception:
                os._exit(1)
        else:
            self._set_winsize_unix(rows, cols)
            self._reader = threading.Thread(target=self._read_loop_unix, daemon=True)
            self._reader.start()

    def _set_winsize_unix(self, rows: int, cols: int) -> None:
        try:
            winsize = struct.pack("HHHH", rows, cols, 0, 0)
            fcntl.ioctl(self.fd, termios.TIOCSWINSZ, winsize)
        except Exception:
            pass

    def _read_loop_unix(self) -> None:
        # The reader owns the end of the session: _alive goes False here or in
        # kill(). Linux reaps a shell while its last output is unread in the
        # PTY, so an exit seen by alive() must not stop the read.
        while self._alive:
            # Read the flag before the wait. Output of an exited shell is in
            # the PTY before the exit, so an empty wait after it means no more.
            exited = self._exited
            self._wait_for_clients()
            try:
                r, _, _ = select.select([self.fd], [], [], 0.2)
                if self.fd in r:
                    data = os.read(self.fd, 65536)
                    if not data:
                        break
                    self._append_output(data)
                elif exited:
                    # No end of file comes while a background job holds the PTY.
                    break
            except (OSError, ValueError):
                break
        self._alive = False
        self._notify_output()

    def _kill_unix(self) -> None:
        # A shell that gets SIGHUP saves its history and ends its jobs.
        self._signal_unix(signal.SIGHUP)
        # The number of a closed fd can come back for another file.
        fd, self.fd = self.fd, -1
        try:
            os.close(fd)
        except OSError:
            pass
        # kill() clears _alive, so _alive_unix never waits on this pid again:
        # reap it here or every closed terminal stays a zombie for good.
        if not self._reap_unix(_HANGUP_GRACE_S):
            self._signal_unix(signal.SIGKILL)
            self._reap_unix(1.0)

    def _signal_unix(self, sig: int) -> None:
        # The pid of a reaped shell can belong to another program.
        if not self._exited:
            try:
                os.kill(self.pid, sig)
            except OSError:
                pass

    def _reap_unix(self, timeout: float) -> bool:
        """Wait for the end of the shell. True when it ended."""
        deadline = time.monotonic() + timeout
        while not self._exited:
            try:
                self._exited = os.waitpid(self.pid, os.WNOHANG)[0] == self.pid
            except OSError:
                self._exited = True
            if not self._exited:
                if time.monotonic() >= deadline:
                    return False
                time.sleep(0.01)
        return True

    def _alive_unix(self) -> bool:
        self._reap_unix(0)
        return self._alive

    # ----- Windows ConPTY ---------------------------------------------------

    def _init_conpty(self, cols: int, rows: int) -> None:
        self._hpc = HPCON()
        self._input_write = wintypes.HANDLE()
        self._output_read = wintypes.HANDLE()
        self._input_read = wintypes.HANDLE()
        self._output_write = wintypes.HANDLE()
        self._process_handle = wintypes.HANDLE()
        self._thread_handle = wintypes.HANDLE()
        self.pid = 0
        self.fd = None  # Unix-only; kept for API symmetry
        self._hpc_closed = False

        _win_check(
            kernel32.CreatePipe(
                ctypes.byref(self._input_read),
                ctypes.byref(self._input_write),
                None,
                0,
            ),
            "CreatePipe input failed",
        )
        _win_check(
            kernel32.CreatePipe(
                ctypes.byref(self._output_read),
                ctypes.byref(self._output_write),
                None,
                0,
            ),
            "CreatePipe output failed",
        )

        size = COORD(cols, rows)
        hr = kernel32.CreatePseudoConsole(
            size,
            self._input_read,
            self._output_write,
            0,
            ctypes.byref(self._hpc),
        )
        if hr != 0:
            self._cleanup_conpty_handles()
            raise OSError(hr, "CreatePseudoConsole failed")

        attr_size = ctypes.c_size_t(0)
        kernel32.InitializeProcThreadAttributeList(None, 1, 0, ctypes.byref(attr_size))
        attr_buf = (ctypes.c_byte * attr_size.value)()
        _win_check(
            kernel32.InitializeProcThreadAttributeList(attr_buf, 1, 0, ctypes.byref(attr_size)),
            "InitializeProcThreadAttributeList failed",
        )

        hpcon_val = ctypes.c_void_p(self._hpc.value)
        _win_check(
            kernel32.UpdateProcThreadAttribute(
                attr_buf,
                0,
                PROC_THREAD_ATTRIBUTE_PSEUDOCONSOLE,
                hpcon_val,
                ctypes.sizeof(hpcon_val),
                None,
                None,
            ),
            "UpdateProcThreadAttribute failed",
        )

        si = STARTUPINFOEXW()
        si.StartupInfo.cb = ctypes.sizeof(STARTUPINFOEXW)
        si.StartupInfo.dwFlags = STARTF_USESTDHANDLES
        si.StartupInfo.hStdInput = self._input_read
        si.StartupInfo.hStdOutput = self._output_write
        si.StartupInfo.hStdError = self._output_write
        si.lpAttributeList = ctypes.cast(attr_buf, ctypes.c_void_p)

        shell = _windows_shell()
        cmd = _windows_shell_command(shell)
        cmd_buf = ctypes.create_unicode_buffer(cmd)

        env = _shell_env()
        env_block = _windows_env_block(env)

        pi = PROCESS_INFORMATION()
        cwd_buf = self._cwd if os.path.isdir(self._cwd) else None
        # Do not OR CREATE_NO_WINDOW: ConPTY shells need a console-compatible
        # process; hiding the window breaks stdin/stdout (hello never appears).
        try:
            _win_check(
                kernel32.CreateProcessW(
                    None,
                    cmd_buf,
                    None,
                    None,
                    False,
                    EXTENDED_STARTUPINFO_PRESENT | CREATE_UNICODE_ENVIRONMENT,
                    env_block,
                    cwd_buf,
                    ctypes.byref(si.StartupInfo),
                    ctypes.byref(pi),
                ),
                "CreateProcessW failed",
            )
        finally:
            kernel32.DeleteProcThreadAttributeList(attr_buf)

        # ConPTY dup'd these ends into the child; close our copies now.
        _close_win_handle(self._input_read)
        _close_win_handle(self._output_write)
        self._input_read = wintypes.HANDLE()
        self._output_write = wintypes.HANDLE()

        self._process_handle = pi.hProcess
        self._thread_handle = pi.hThread
        self.pid = pi.dwProcessId

        self._reader = threading.Thread(target=self._read_loop_conpty, daemon=True)
        self._reader.start()

    def _read_loop_conpty(self) -> None:
        # The reader owns the end of the session, as on Unix. The pipe ends
        # only after _close_pseudoconsole: see _alive_conpty and kill().
        while self._alive:
            self._wait_for_clients()
            buf = ctypes.create_string_buffer(65536)
            nread = wintypes.DWORD(0)
            ok = kernel32.ReadFile(
                self._output_read,
                buf,
                65536,
                ctypes.byref(nread),
                None,
            )
            if not ok or nread.value == 0:
                break
            self._append_output(buf.raw[: nread.value])
        self._alive = False
        self._notify_output()

    def _cleanup_conpty_handles(self) -> None:
        _close_win_handle(getattr(self, "_input_read", None))
        _close_win_handle(getattr(self, "_input_write", None))
        _close_win_handle(getattr(self, "_output_read", None))
        _close_win_handle(getattr(self, "_output_write", None))
        _close_win_handle(getattr(self, "_process_handle", None))
        _close_win_handle(getattr(self, "_thread_handle", None))
        self._close_pseudoconsole()

    def _close_pseudoconsole(self) -> None:
        with self._lock:
            if self._hpc_closed or not self._hpc:
                return
            hpc, self._hpc, self._hpc_closed = self._hpc, HPCON(), True
        try:
            kernel32.ClosePseudoConsole(hpc)
        except Exception:
            pass

    def _kill_conpty(self) -> None:
        self._close_pseudoconsole()
        if getattr(self, "_process_handle", None):
            try:
                kernel32.TerminateProcess(self._process_handle, 1)
            except Exception:
                pass
        _close_win_handle(getattr(self, "_input_write", None))
        _close_win_handle(getattr(self, "_output_read", None))
        _close_win_handle(getattr(self, "_process_handle", None))
        _close_win_handle(getattr(self, "_thread_handle", None))
        self._input_write = wintypes.HANDLE()
        self._output_read = wintypes.HANDLE()
        self._process_handle = wintypes.HANDLE()
        self._thread_handle = wintypes.HANDLE()

    def _alive_conpty(self) -> bool:
        if not self._exited:
            code = wintypes.DWORD()
            self._exited = not (
                self._process_handle
                and kernel32.GetExitCodeProcess(self._process_handle, ctypes.byref(code))
                and code.value == STILL_ACTIVE
            )
            if self._exited:
                # ConPTY gives no end of file when the shell exits. The close
                # makes conhost write the last output and then end the pipe.
                # On Windows build 20348 the close waits until a reader drains
                # the pipe, so it must not run on the thread of the caller.
                threading.Thread(target=self._close_pseudoconsole, daemon=True).start()
        return self._alive

    # ----- Public API -------------------------------------------------------

    def _append_output(self, data: bytes) -> None:
        with self._lock:
            self._total_output += len(data)
            self._buffer.extend(data)
            if len(self._buffer) > _BUFFER_CAP:
                del self._buffer[:len(self._buffer) - _BUFFER_CAP]
            self._output_ready.notify_all()

    def _wait_for_clients(self) -> None:
        """Hold the shell while a client that reads is far behind.

        Without this, fast output is cut from the buffer before a client on
        the same machine has it.
        """
        with self._lock:
            while self._alive:
                oldest = time.monotonic() - _CLIENT_STALL_S
                if not any(self._total_output - offset > _CLIENT_LAG and at > oldest
                           for offset, at in self._clients.values()):
                    return
                self._output_ready.wait(0.1)

    def _notify_output(self) -> None:
        with self._lock:
            self._output_ready.notify_all()

    def wait_output(self, offset: int, timeout: float) -> None:
        """Block until output past ``offset`` exists, the shell ends, or timeout."""
        with self._lock:
            self._output_ready.wait_for(
                lambda: self._total_output != offset or not self._alive, timeout)

    def read_output(self, offset: int) -> tuple:
        """Atomic (bytes, absolute end, actual start, gap reason) snapshot.

        Invalid/future cursors replay retained bytes, matching legacy clamping.
        Old cursors resume at the retained boundary and explicitly report loss.
        """
        with self._lock:
            total = self._total_output
            retained_start = total - len(self._buffer)
            reason = None
            if not isinstance(offset, int) or isinstance(offset, bool) or offset < 0:
                offset, reason = retained_start, "invalid_cursor"
            elif offset > total:
                offset, reason = retained_start, "cursor_ahead"
            elif offset < retained_start:
                offset, reason = retained_start, "trimmed"
            data = bytes(self._buffer[offset - retained_start:])
            # The client has all bytes before the offset that it asks for.
            now = time.monotonic()
            clients = {k: v for k, v in self._clients.items() if v[1] > now - _CLIENT_STALL_S}
            clients[threading.get_ident()] = (offset, now)
            self._clients = clients
            self._output_ready.notify_all()
            if data:
                self.last_activity = time.time()
            return data, total, offset, reason

    def read_since(self, offset: int) -> tuple:
        """Return (bytes, absolute cursor); feed the returned cursor back unchanged.

        The tuple schema is unchanged. Zero reads all retained output. Offsets
        relative to the retained buffer are no longer valid after trimming.
        Call read_output when the reader needs explicit gap metadata.
        """
        data, total, _start, _reason = self.read_output(offset)
        return data, total

    def write(self, data: str) -> int:
        """Return bytes accepted by the PTY, not proof of command execution."""
        if not self._alive:
            return 0
        self.last_activity = time.time()
        if os.name == "nt":
            return self._write_conpty(data)
        return self._write_unix(data)

    def _write_unix(self, data: str) -> int:
        try:
            return os.write(self.fd, data.encode("utf-8", "replace"))
        except OSError:
            return 0

    def _write_conpty(self, data: str) -> int:
        payload = data.encode("utf-8", "replace")
        written = wintypes.DWORD(0)
        ok = kernel32.WriteFile(
            self._input_write,
            payload,
            len(payload),
            ctypes.byref(written),
            None,
        )
        return written.value if ok else 0

    def resize(self, rows: int, cols: int) -> None:
        # Callers (xterm FitAddon / termios) pass (rows, cols); clamp_pty_dims
        # takes (cols, rows). Unpack deliberately — not a swapped-args bug.
        cols, rows = clamp_pty_dims(cols, rows)
        self.rows, self.cols = rows, cols
        self.last_activity = time.time()
        if os.name == "nt":
            # The lock keeps the handle open: the exit of the shell closes it.
            with self._lock:
                if self._hpc and not self._hpc_closed:
                    try:
                        kernel32.ResizePseudoConsole(self._hpc, COORD(cols, rows))
                    except Exception:
                        pass
        else:
            self._set_winsize_unix(rows, cols)

    def alive(self) -> bool:
        if not self._alive:
            return False
        if os.name == "nt":
            return self._alive_conpty()
        return self._alive_unix()

    def kill(self) -> None:
        self._alive = False
        self._notify_output()
        if os.name == "nt":
            self._kill_conpty()
        else:
            self._kill_unix()


class PtyManager:
    def __init__(self):
        self._sessions = {}
        self._lock = threading.Lock()

    # A shell that ignores SIGHUP takes seconds to end, and the other terminals
    # need the lock in that time. So the caller ends the dropped sessions with
    # _end after it gives the lock back.

    def _drop_oldest_locked(self) -> List[PtySession]:
        """Drop the least-recently-active sessions until a new one has room."""
        dropped = []
        while len(self._sessions) >= MAX_PTY_SESSIONS:
            oldest = min(
                self._sessions.values(),
                key=lambda s: getattr(s, "last_activity", 0.0),
            )
            dropped.append(self._sessions.pop(oldest.id))
        return dropped

    def _drop_stale_locked(self) -> List[PtySession]:
        """Drop dead and idle-expired sessions."""
        now = time.time()
        stale = []
        for sid, s in self._sessions.items():
            try:
                dead = not s.alive()
            except Exception as exc:
                _diag_note("pty_manager.reap_alive", exc)
                dead = True
            idle = (now - getattr(s, "last_activity", now)) >= PTY_IDLE_TTL_S
            if dead or idle:
                stale.append(sid)
        return [self._sessions.pop(sid) for sid in stale]

    @staticmethod
    def _end(dropped: List[PtySession]) -> None:
        for s in dropped:
            try:
                s.kill()
            except Exception as exc:
                _diag_note("pty_manager.end_kill", exc)

    def create(self, cwd: str = None, cols: int = 80, rows: int = 24) -> PtySession:
        with self._lock:
            dropped = self._drop_stale_locked() + self._drop_oldest_locked()
        self._end(dropped)
        s = PtySession(cwd=cwd, cols=cols, rows=rows)
        with self._lock:
            dropped = self._drop_stale_locked() + self._drop_oldest_locked()
            self._sessions[s.id] = s
        self._end(dropped)
        return s

    def get(self, sid: str):
        with self._lock:
            return self._sessions.get(sid)

    def kill(self, sid: str):
        with self._lock:
            s = self._sessions.pop(sid, None)
        if s:
            s.kill()

    def reap(self):
        with self._lock:
            dropped = self._drop_stale_locked()
        self._end(dropped)
