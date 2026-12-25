"""Start a *local* Portable LLM Wiki backend when the user has configured one.

Marionette is a *client* of the wiki (it reads WIKI_API_BASE / WIKI_OWNER_TOKEN).
Fresh installs stay unconfigured so the UI can guide users to portablellm.wiki
(hosted) instead of silently cloning a local demo that clobbers or confuses a
real wiki later.

When WIKI_API_BASE / HARNESS_WIKI_URL points at loopback:

  1. If a wiki backend is already answering /healthz, do nothing.
  2. Otherwise look for an existing backend checkout to launch (discovery order
     below).
  3. Otherwise PROVISION one: shallow-clone the public wiki repo into a managed
     directory, create its venv + install backend deps (uv preferred, stdlib
     venv fallback), generate an OWNER_TOKEN, write backend/.env pointed at the
     bundled demo wiki, and persist the token to Marionette's wiki.json -- but
     never overwrite an already-configured remote (hosted) wiki.json.

Everything here is pure Python over `git` + `uv` (both guaranteed by every
installer), so it is identical across macOS, Windows, and Linux -- universality
comes for free with no per-OS installer surgery.

Discovery order for an existing backend dir:
  1. $MARIONETTE_WIKI_DIR (explicit override)
  2. the managed clone under $MARIONETTE_WIKI_HOME (default ~/.marionette/wiki)
  3. ~/portable-llm-wiki/backend (a developer checkout)

Only candidates with a usable backend/.env (WIKI_ROOT set) are selected.
A bare protocol checkout without .env is skipped so we do not spawn a
process that immediately dies with "WIKI_ROOT is not set".

Opt out entirely with MARIONETTE_NO_WIKI=1. The backend is spawned detached so
it survives Marionette backend respawns and stays available to other clients
(e.g. the Cursor wiki MCP). A prior instance is detected via /healthz so we
never double-start.
"""
from __future__ import annotations

import importlib.util
import os
import secrets
import shutil
import subprocess
import sys
import threading
import time
import urllib.request
from urllib.parse import urlparse

_LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1"}
_WIKI_REPO_URL = "https://github.com/professorpalmer/portable-llm-wiki.git"
_DEFAULT_BASE = "http://127.0.0.1:8000"
_IS_WINDOWS = os.name == "nt"

_started_proc = None
_ensure_lock = threading.Lock()

# Best-effort self-healing is throttled per process: the venv repair runs at
# most once, and a failed spawn/health-wait schedules at most _MAX_RETRIES
# delayed retries so a broken environment never spins forever.
_MAX_RETRIES = 3
_retry_count = 0
_retry_timer = None
_venv_repair_attempted = False


def _opted_out() -> bool:
    return os.environ.get("MARIONETTE_NO_WIKI", "").strip().lower() in {"1", "true", "yes"}


def _wiki_base() -> str:
    """Configured wiki API base, or empty when the user has not connected one.

    Deliberately does NOT default to 127.0.0.1:8000 -- that default caused
    first-run auto-provision to register a local demo wiki and clobber (or
    preempt) a hosted portablellm.wiki connection.
    """
    return (
        os.environ.get("WIKI_API_BASE")
        or os.environ.get("HARNESS_WIKI_URL")
        or ""
    ).strip().rstrip("/")


def _is_local(base: str) -> bool:
    try:
        return (urlparse(base).hostname or "") in _LOCAL_HOSTS
    except Exception:
        return False


def _healthz(base: str, timeout: float = 2.0) -> bool:
    for path in ("/healthz", "/health"):
        try:
            with urllib.request.urlopen(base + path, timeout=timeout) as resp:
                if resp.status == 200:
                    return True
        except Exception:
            continue
    return False


def _managed_home() -> str:
    override = os.environ.get("MARIONETTE_WIKI_HOME", "").strip()
    # A full path: the commands run in other folders.
    return os.path.abspath(os.path.expanduser(override or os.path.join("~", ".marionette", "wiki")))


def _is_backend_dir(path: str) -> bool:
    return bool(path) and os.path.isfile(os.path.join(path, "app", "main.py"))


def _backend_env_ready(path: str) -> bool:
    """True when backend/.env exists and declares a non-empty WIKI_ROOT.

    Without this, a developer checkout of portable-llm-wiki (app/ present,
    no .env) wins discovery and uvicorn dies immediately on import with
    RuntimeError: WIKI_ROOT is not set -- leaving the panel unreachable.
    """
    if not path:
        return False
    env_file = os.path.join(path, ".env")
    if not os.path.isfile(env_file):
        return False
    try:
        with open(env_file, encoding="utf-8", errors="replace") as f:
            for line in f:
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                key, _, val = line.partition("=")
                if key.strip() == "WIKI_ROOT" and val.strip():
                    return True
    except Exception:
        return False
    return False


def _find_existing_backend_dir() -> str | None:
    candidates = []
    override = os.environ.get("MARIONETTE_WIKI_DIR", "").strip()
    if override:
        candidates.append(os.path.abspath(os.path.expanduser(override)))
    # Managed provisioned checkout first: it always has a generated .env.
    # Developer ~/portable-llm-wiki/backend is second so a bare clone without
    # .env cannot shadow the working managed backend.
    candidates.append(os.path.join(_managed_home(), "backend"))
    candidates.append(os.path.expanduser(os.path.join("~", "portable-llm-wiki", "backend")))
    for path in candidates:
        if _is_backend_dir(path) and _backend_env_ready(path):
            return path
    return None


def _venv_bin(venv_dir: str, name: str) -> str:
    """Path to an executable inside a venv, OS-aware (Scripts/*.exe on Windows)."""
    if _IS_WINDOWS:
        return os.path.join(venv_dir, "Scripts", name + ".exe")
    return os.path.join(venv_dir, "bin", name)


_LOG_MAX_BYTES = 5 * 1024 * 1024


def _log_path() -> str:
    """The log sits in the harness state root, so a test state dir isolates it."""
    root = (os.environ.get("HARNESS_STATE_DIR") or "").strip()
    if not root:
        root = os.path.join(os.path.expanduser("~"), ".pmharness")
    return os.path.join(root, "wiki-backend.log")


def _log_handle():
    try:
        log_path = _log_path()
        os.makedirs(os.path.dirname(log_path), exist_ok=True)
        try:
            if os.path.getsize(log_path) > _LOG_MAX_BYTES:
                os.replace(log_path, log_path + ".1")
        except OSError:
            pass
        return open(log_path, "ab", buffering=0)
    except Exception:
        return subprocess.DEVNULL


def _log_line(log, message: str) -> None:
    """Best-effort line to the wiki-backend log; log may be DEVNULL (an int)."""
    try:
        if hasattr(log, "write"):
            log.write(("[marionette] " + message.rstrip() + "\n").encode("utf-8", "replace"))
    except Exception:
        pass


def _python_is_usable(exe: str) -> bool:
    """Reject interpreters that cannot actually run.

    On Windows, `shutil.which('python')` often resolves to the WindowsApps
    execution-alias stub, which prints "Python was not found; run without
    arguments to install from the Microsoft Store" and exits immediately --
    spawning uvicorn with it produces an endlessly dead backend. Filter those
    out by path, then confirm the interpreter answers `--version`.
    """
    if not exe:
        return False
    if "windowsapps" in exe.lower():
        return False
    try:
        result = subprocess.run(
            [exe, "--version"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            stdin=subprocess.DEVNULL, timeout=10,
        )
        return result.returncode == 0
    except Exception:
        return False


def _validated_which_python() -> str | None:
    for name in ("python3", "python"):
        exe = shutil.which(name)
        if exe and _python_is_usable(exe):
            return exe
    return None


def _uvicorn_importable() -> bool:
    try:
        return importlib.util.find_spec("uvicorn") is not None
    except Exception:
        return False


def _run(cmd: list[str], cwd: str | None, log) -> bool:
    try:
        subprocess.run(
            cmd, cwd=cwd, stdout=log, stderr=log, stdin=subprocess.DEVNULL,
            check=True,
        )
        return True
    except Exception:
        return False


def _read_env_token(env_file: str) -> str:
    try:
        with open(env_file, encoding="utf-8", errors="replace") as f:
            for line in f:
                line = line.strip()
                if line.startswith("OWNER_TOKEN="):
                    return line.split("=", 1)[1].strip()
    except Exception:
        pass
    return ""


def _ensure_backend_venv(backend_dir: str, log) -> None:
    """Create the backend venv and install its deps (uv preferred, stdlib venv
    fallback). Idempotent and best-effort: shared by first-time provisioning
    and by the repair path when an existing checkout's venv is missing/broken."""
    venv_dir = os.path.join(backend_dir, ".venv")
    venv_py = _venv_bin(venv_dir, "python")
    requirements = os.path.join(backend_dir, "requirements.txt")
    uv = shutil.which("uv")
    if os.path.isfile(_venv_bin(venv_dir, "uvicorn")):
        return
    if uv:
        _run([uv, "venv", venv_dir], backend_dir, log)
    if not os.path.isfile(venv_py):
        base_py = sys.executable if _python_is_usable(sys.executable) else _validated_which_python()
        if base_py:
            _run([base_py, "-m", "venv", venv_dir], backend_dir, log)
    if os.path.isfile(requirements):
        installed = False
        if uv and os.path.isfile(venv_py):
            installed = _run(
                [uv, "pip", "install", "--python", venv_py, "-r", requirements],
                backend_dir, log)
        if not installed:
            pip = _venv_bin(venv_dir, "pip")
            if os.path.isfile(pip):
                _run([pip, "install", "-r", requirements], backend_dir, log)


def _repair_backend_venv_once(backend_dir: str, log) -> None:
    """Best-effort rebuild of a missing/broken backend venv, at most once per
    process so a hopeless environment doesn't reinstall on every ensure call."""
    global _venv_repair_attempted
    if _venv_repair_attempted:
        return
    _venv_repair_attempted = True
    _log_line(log, f"wiki backend venv missing/broken in {backend_dir}; attempting repair")
    try:
        _ensure_backend_venv(backend_dir, log)
    except Exception as exc:
        _log_line(log, f"wiki backend venv repair failed: {exc}")


def _provision_wiki(log) -> str | None:
    """Clone + set up a managed wiki backend. Idempotent. Returns backend dir or None."""
    home = _managed_home()
    backend_dir = os.path.join(home, "backend")

    git = shutil.which("git")
    if not git:
        return None

    # 1. Clone (shallow) if the checkout is missing.
    if not _is_backend_dir(backend_dir):
        try:
            os.makedirs(os.path.dirname(home), exist_ok=True)
        except Exception:
            pass
        if os.path.isdir(home) and not os.listdir(home):
            try:
                os.rmdir(home)
            except Exception:
                pass
        if not os.path.isdir(home):
            if not _run([git, "clone", "--depth", "1", _WIKI_REPO_URL, home], None, log):
                return None
        if not _is_backend_dir(backend_dir):
            return None

    # 2. venv + backend deps (uv preferred, stdlib venv fallback). Idempotent.
    _ensure_backend_venv(backend_dir, log)

    from .wiki_config import get_wiki_config, is_remote_wiki_base, set_wiki_config
    existing_base = (
        (get_wiki_config().get("api_base") or "").strip()
        or (os.environ.get("WIKI_API_BASE") or "").strip()
        or (os.environ.get("HARNESS_WIKI_URL") or "").strip()
    )
    # The server starts at the configured address, so that one stays.
    base = existing_base.rstrip("/") if _is_local(existing_base) else _DEFAULT_BASE

    # 3. backend/.env with a generated OWNER_TOKEN, pointed at the bundled demo.
    env_file = os.path.join(backend_dir, ".env")
    token = _read_env_token(env_file)
    wiki_root = os.path.join(home, "wiki-demo")
    if not os.path.isdir(wiki_root):
        wiki_root = home
    if not token:
        token = secrets.token_hex(32)
        try:
            with open(env_file, "w", encoding="utf-8") as f:
                f.write(
                    "# Generated by Marionette wiki auto-provision\n"
                    f"WIKI_ROOT={wiki_root}\n"
                    f"OWNER_TOKEN={token}\n"
                    "DEFAULT_TIER=private\n"
                    "CORS_ORIGINS=http://localhost:3000,http://127.0.0.1:3000\n"
                    f"PUBLIC_BASE_URL={base.replace('127.0.0.1', 'localhost')}\n"
                )
        except Exception:
            return backend_dir
    elif not _backend_env_ready(backend_dir):
        try:
            with open(env_file, "a", encoding="utf-8") as f:
                f.write(f"\nWIKI_ROOT={wiki_root}\n")
        except OSError:
            return backend_dir

    # 4. Register the token so Marionette's WikiClient authenticates as owner.
    # Never clobber a remote/hosted wiki.json -- first-boot local provision used
    # to overwrite api.portablellm.wiki with 127.0.0.1:8000 + a random token.
    if token:
        try:
            if is_remote_wiki_base(existing_base):
                _log_line(
                    log,
                    "skipping wiki.json registration: remote wiki already configured",
                )
            else:
                set_wiki_config(api_base=base, owner_token=token)
        except Exception:
            pass

    return backend_dir if _is_backend_dir(backend_dir) else None


def _uvicorn_cmd(backend_dir: str, port: int, host: str = "127.0.0.1") -> list[str] | None:
    """Pick the best way to launch uvicorn, most-reliable first:

      1. the backend venv's uvicorn executable
      2. the backend venv's python -m uvicorn
      3. this process's interpreter, if uvicorn is importable here
      4. a validated python3/python from PATH (WindowsApps stubs rejected)

    Returns None when nothing usable exists rather than spawning a dead stub.
    """
    args = ["app.main:app", "--host", host, "--port", str(port), "--no-access-log"]
    venv_dir = os.path.abspath(os.path.join(backend_dir, ".venv"))
    venv_uvicorn = _venv_bin(venv_dir, "uvicorn")
    if os.path.isfile(venv_uvicorn):
        return [venv_uvicorn] + args
    venv_py = _venv_bin(venv_dir, "python")
    if os.path.isfile(venv_py) and _python_is_usable(venv_py):
        return [venv_py, "-m", "uvicorn"] + args
    if _uvicorn_importable() and _python_is_usable(sys.executable):
        return [sys.executable, "-m", "uvicorn"] + args
    which_py = _validated_which_python()
    if which_py:
        return [which_py, "-m", "uvicorn"] + args
    return None


def _spawn(cmd: list[str], cwd: str, log):
    kwargs = dict(cwd=cwd, stdout=log, stderr=log, stdin=subprocess.DEVNULL)
    if os.name == "posix":
        kwargs["start_new_session"] = True
    else:
        # Detach from Marionette's process group so it survives respawns,
        # without flashing a console window on every launch. Deliberately NOT
        # DETACHED_PROCESS: it is mutually exclusive with CREATE_NO_WINDOW at
        # the CreateProcess level, and combining them made Windows Terminal
        # open a visible window for uvicorn. CREATE_NO_WINDOW alone gives the
        # child its own hidden console, which is detachment enough.
        kwargs["creationflags"] = (
            subprocess.CREATE_NEW_PROCESS_GROUP
            | getattr(subprocess, "CREATE_NO_WINDOW", 0)
        )
    kwargs.setdefault("encoding", "utf-8")
    kwargs.setdefault("errors", "replace")
    return subprocess.Popen(cmd, **kwargs)


def _stop_started_proc() -> None:
    """Stop the uvicorn this process spawned. An adopted backend is not ours."""
    global _started_proc
    proc, _started_proc = _started_proc, None
    if proc is None or proc.poll() is not None:
        return
    try:
        if os.name == "posix":
            import signal
            os.killpg(proc.pid, signal.SIGTERM)
        else:
            proc.terminate()
        proc.wait(5)
    except Exception:
        try:
            proc.kill()
            proc.wait(2)
        except Exception:
            pass


_exit_stop_registered = False


def _register_exit_stop() -> None:
    # uvicorn runs in its own session so a harness crash-respawn can adopt it,
    # which also puts it outside the group Electron kills on quit. A clean
    # harness exit therefore stops it here.
    global _exit_stop_registered
    if not _exit_stop_registered:
        import atexit
        atexit.register(_stop_started_proc)
        _exit_stop_registered = True


def _schedule_retry(log) -> None:
    """After a failed spawn/health-wait, retry once in the background.

    A single delayed daemon Timer (30s), capped at _MAX_RETRIES per process, so
    a transiently broken environment (e.g. venv mid-repair) self-heals without
    ever spinning forever.
    """
    global _retry_count, _retry_timer
    if _retry_count >= _MAX_RETRIES:
        return
    if _retry_timer is not None and _retry_timer.is_alive():
        return
    _retry_count += 1
    _log_line(log, f"wiki backend start failed; retry {_retry_count}/{_MAX_RETRIES} in 30s")
    _retry_timer = threading.Timer(30.0, lambda: ensure_wiki_backend_running())
    _retry_timer.daemon = True
    _retry_timer.start()


def ensure_wiki_backend_running(wait_secs: float = 90.0, allow_provision: bool = True) -> dict:
    """Ensure a local wiki backend is up, provisioning one if needed.

    Returns a small status dict; never raises. Safe to call repeatedly.
    """
    global _started_proc
    with _ensure_lock:
        if _opted_out():
            return {"started": False, "reason": "opted out (MARIONETTE_NO_WIKI)"}

        base = _wiki_base()
        if not base:
            # Fresh install: leave wiki unconfigured so the UI guides the user
            # to portablellm.wiki instead of auto-cloning a local demo.
            return {"started": False, "reason": "wiki not configured"}
        if not _is_local(base):
            return {"started": False, "reason": "wiki configured at a remote URL"}
        if _healthz(base):
            return {"started": False, "reason": "already running"}

        log = _log_handle()
        try:
            return _start_locked(base, log, wait_secs, allow_provision)
        finally:
            if hasattr(log, "close"):
                log.close()


def _start_locked(base: str, log, wait_secs: float, allow_provision: bool) -> dict:
    global _started_proc
    try:
        port = urlparse(base).port
    except ValueError:
        port = None
    if not port:
        # Each request goes to port 80 then, and no server of ours is there.
        return {"started": False, "reason": "the local wiki address has no port, for example :8000"}
    backend_dir = _find_existing_backend_dir()
    if not backend_dir and allow_provision:
        backend_dir = _provision_wiki(log)
    if not backend_dir:
        return {"started": False, "reason": "no wiki backend available"}

    if not os.path.isfile(_venv_bin(os.path.join(backend_dir, ".venv"), "python")):
        _repair_backend_venv_once(backend_dir, log)

    host = "::1" if urlparse(base).hostname == "::1" else "127.0.0.1"
    cmd = _uvicorn_cmd(backend_dir, port, host)
    if not cmd:
        _log_line(log, "no usable python for uvicorn; not spawning")
        return {"started": False, "reason": "no usable python for uvicorn"}

    # Our own unhealthy spawn from an earlier attempt must not linger.
    _stop_started_proc()
    try:
        _started_proc = _spawn(cmd, backend_dir, log)
        _register_exit_stop()
    except Exception as exc:
        _schedule_retry(log)
        return {"started": False, "reason": f"spawn failed: {exc}"}

    deadline = time.monotonic() + wait_secs
    while time.monotonic() < deadline:
        if _healthz(base, timeout=1.5):
            return {"started": True, "reason": "backend up",
                    "dir": backend_dir, "port": port}
        if _started_proc.poll() is not None:
            _schedule_retry(log)
            return {"started": False, "reason": "backend exited during startup"}
        time.sleep(0.5)
    _stop_started_proc()
    _schedule_retry(log)
    return {"started": False, "reason": "timeout waiting for /healthz"}


def ensure_wiki_backend_async() -> None:
    """Run ensure_wiki_backend_running on a daemon thread so startup never blocks
    on cloning/installing/health-waiting."""
    threading.Thread(
        target=lambda: ensure_wiki_backend_running(),
        daemon=True,
    ).start()
