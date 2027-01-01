"""Command execution policy: timeout resolution + danger classification.

PM-free and pure so it unit-tests fast and hermetically (AGENTS.md: the intent/
policy layer stays execution-free). Two responsibilities:

1. resolve_timeout(): how long a shell command may run. Hermes lets you turn
   timeouts off; we mirror that via HARNESS_COMMAND_TIMEOUT (seconds; 0 or
   "none"/"off" => unbounded). Default stays 120s so a fresh full-auto session
   cannot launch an unbounded remote command out of the box.

2. classify_command(): screen a shell command for irreversible or remote-reaching
   operations BEFORE execution. In full-auto (unattended) mode the harness pauses
   on a DANGER verdict and requires human approval -- the safety Hermes gets from
   its interactive destructive-op confirmation, which an autonomous loop otherwise
   lacks. In interactive co-working the human already sees every command, so the
   guard only bites in auto-mode.

The classifier is intentionally conservative: it flags by PATTERN, accepts that it
will sometimes flag a benign command (a false positive costs one approval click),
and never tries to "sanitize" or rewrite a command -- it only labels it.
"""
from __future__ import annotations

import atexit
import codecs
import io
import os
import re
import subprocess
import threading
import time
from dataclasses import dataclass
from typing import Any, Iterable

DEFAULT_TIMEOUT = 120
# When the operator sets HARNESS_COMMAND_TIMEOUT=0/off, commands are "unbounded"
# but still get this safety ceiling so a hung pytest cannot pin the turn forever.
# Set HARNESS_COMMAND_HARD_CEILING=0/off to opt out of the ceiling entirely.
DEFAULT_HARD_CEILING = 900
MAX_CAPTURED_OUTPUT = 2 * 1024 * 1024  # 2 MiB
# The largest ``timeout_s`` a model can set on one foreground run_command.
# HARNESS_COMMAND_MAX_TIMEOUT sets it (seconds; 0/off -> no maximum).
# A time limit that the model sets is an idea from arXiv 2612.02442 (Freehand).
MODEL_TIMEOUT_MAX_ENV = "HARNESS_COMMAND_MAX_TIMEOUT"
DEFAULT_MODEL_TIMEOUT_MAX = 3600
# ``harness exec`` has no person who waits, and its caller bounds the run.
EXEC_MODEL_TIMEOUT_MAX = 86400

# Explicit ownership registry for Marionette-spawned run_cancellable trees.
# Keyed by id(cancel_event) (or another owner token) — NEVER by cwd scan.
# Stop/interrupt reaps only these handles so user terminals and foreign
# Puppetmaster dashboard processes stay untouched.
_owned_command_lock = threading.Lock()
# Held from Popen until the process is in the registry, and by the exit sweep:
# a command that starts while the interpreter exits is registered before the
# sweep reads the registry, or it does not start.
_spawn_gate = threading.Lock()
_exiting = False
_owned_command_procs: dict[int, dict[int, Any]] = {}


def _owner_token(owner: Any) -> int | None:
    if owner is None:
        return None
    try:
        return id(owner)
    except Exception:
        return None


def register_owned_command_proc(owner: Any, proc: Any) -> None:
    """Record a Marionette-owned tool process for Stop hard-cancel."""
    token = _owner_token(owner)
    pid = getattr(proc, "pid", None)
    if token is None or pid is None:
        return
    try:
        pid_i = int(pid)
    except Exception:
        return
    if pid_i <= 1:
        return
    with _owned_command_lock:
        bucket = _owned_command_procs.setdefault(token, {})
        bucket[pid_i] = proc


def unregister_owned_command_proc(owner: Any, proc: Any) -> None:
    """Drop a finished/reaped owned tool process (PID-reuse safe)."""
    token = _owner_token(owner)
    pid = getattr(proc, "pid", None)
    if token is None or pid is None:
        return
    try:
        pid_i = int(pid)
    except Exception:
        return
    with _owned_command_lock:
        bucket = _owned_command_procs.get(token)
        if not bucket:
            return
        bucket.pop(pid_i, None)
        if not bucket:
            _owned_command_procs.pop(token, None)


def clear_owned_command_registry_for_tests() -> None:
    """Test helper: drop all owned command-process provenance."""
    with _owned_command_lock:
        _owned_command_procs.clear()


def owned_command_pids_for_tests(owner: Any = None) -> list[int]:
    """Test helper: list registered owned PIDs (optionally for one owner)."""
    with _owned_command_lock:
        if owner is None:
            out: list[int] = []
            for bucket in _owned_command_procs.values():
                out.extend(bucket.keys())
            return out
        token = _owner_token(owner)
        if token is None:
            return []
        return list(_owned_command_procs.get(token, {}).keys())


def kill_left_group(leader: int) -> bool:
    """End the group of a dead child of ours (POSIX). Its programs can live longer.

    The system does not give the number of a group to a new process while the
    group has a member. A live process with the number of the leader is thus not
    ours: our group was empty before it started.
    """
    import signal

    if os.name != "posix" or leader <= 1:
        return False
    try:
        table = subprocess.run(
            ["ps", "-axo", "pid=,pgid="], capture_output=True, text=True, timeout=2,
        ).stdout
        members = [row[0] for row in map(str.split, table.splitlines()) if row[1:] == [str(leader)]]
        if not members or str(leader) in members or leader == os.getpgrp():
            return False
        os.killpg(leader, signal.SIGKILL)
        return True
    except (OSError, subprocess.SubprocessError):
        return False


def _descendants_outside_group(root: int) -> list[int]:
    """Live descendants of ``root`` that are not in its process group (POSIX).

    ``timeout N cmd``, ``setsid`` and shell job control put a child in a new
    group, and a kill of the group of ``root`` does not reach it. No ``ps``
    gives an empty list.
    """
    try:
        table = subprocess.run(
            ["ps", "-axo", "pid=,ppid=,pgid="], capture_output=True, text=True, timeout=2,
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return []
    children: dict[int, list[tuple[int, int]]] = {}
    for line in table.splitlines():
        try:
            pid, ppid, pgid = (int(part) for part in line.split())
        except ValueError:
            continue
        children.setdefault(ppid, []).append((pid, pgid))
    outside: list[int] = []
    seen = {root}
    pending = [root]
    while pending:
        for pid, pgid in children.get(pending.pop(), ()):
            if pid in seen:
                continue
            seen.add(pid)
            pending.append(pid)
            if pgid != root:
                outside.append(pid)
    return outside


def kill_process_group(proc: Any) -> bool:
    """Kill a process group spawned by run_cancellable. Best-effort; never raises.

    Windows uses CREATE_NEW_PROCESS_GROUP + taskkill /T. POSIX hard deadlines
    use SIGKILL immediately, with no additional cooperative SIGTERM grace.
    Requires the dedicated group created by run_cancellable. On POSIX, a
    descendant that left the group gets SIGKILL too.
    Returns True when a kill was attempted.
    """
    if proc is None:
        return False
    pid = getattr(proc, "pid", None)
    if pid is None:
        return False
    try:
        pid_i = int(pid)
    except Exception:
        return False
    if pid_i <= 1:
        return False
    me = os.getpid()
    parent = os.getppid()
    if pid_i in (me, parent):
        return False

    import signal

    if os.name != "posix":
        try:
            subprocess.run(
                ["taskkill", "/PID", str(pid_i), "/T", "/F"],
                capture_output=True,
                timeout=5,
            )
        except Exception:
            pass
        try:
            proc.kill()
            proc.wait(timeout=1)
        except Exception:
            pass
        return True

    # Read the tree before the kill: a child of a dead parent has no link to it.
    outside = _descendants_outside_group(pid_i) if proc.returncode is None else []
    # Popen.poll/wait use this same lock. Keep the child unreaped until
    # signaling: once reaped, its PID/group ID can be reused by a foreign job.
    with proc._waitpid_lock:
        if proc.returncode is not None:
            return False
        try:
            os.killpg(pid_i, signal.SIGKILL)
        except ProcessLookupError:
            pass
        except OSError:
            return False
    for pid in outside:
        if pid in (me, parent):
            continue
        try:
            os.kill(pid, signal.SIGKILL)
        except OSError:
            pass
    try:
        proc.wait(timeout=1)
    except subprocess.TimeoutExpired:
        pass

    return True


def kill_owned_command_procs(owners: Iterable[Any], *, cut: bool = False) -> dict[str, Any]:
    """Synchronously kill Marionette-owned command trees for the given owners.

    Ownership is registry-only (register_owned_command_proc). Foreign processes
    whose cwd happens to match the workspace are never targeted. *cut*: no
    Stop, so each process gets the mark that its end is not its own.
    """
    tokens: list[int] = []
    for owner in owners or ():
        token = _owner_token(owner)
        if token is not None and token not in tokens:
            tokens.append(token)
    if cut:
        with _owned_command_lock:
            for token in tokens:
                for proc in (_owned_command_procs.get(token) or {}).values():
                    proc.marionette_cut = True
    return _kill_owned_tokens(tokens)


def kill_all_owned_command_procs() -> dict[str, Any]:
    """Kill every Marionette-owned command tree. Runs at interpreter exit.

    A background command runs in its own process group on a daemon thread.
    Without this, the tree outlives a ``harness exec`` run or a backend that
    shuts down.
    """
    global _exiting
    with _spawn_gate:
        _exiting = True
        with _owned_command_lock:
            tokens = list(_owned_command_procs)
    return _kill_owned_tokens(tokens)


atexit.register(kill_all_owned_command_procs)


# A busy machine needs more than a moment to end a killed process.
_KILL_CONFIRM_SECONDS = 3.0


def _has_ended(proc: Any, deadline: float) -> bool:
    """True when *proc* ends before *deadline* (``time.monotonic``).

    One poll() is no proof: it also says None while another thread waits for
    the same process.
    """
    while True:
        try:
            if proc.poll() is not None:
                return True
        except Exception:
            return False
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.02)


def _kill_owned_tokens(tokens: list[int]) -> dict[str, Any]:
    if not tokens:
        return {"killed": 0, "signaled": [], "orphaned": []}

    targets: list[tuple[int, int, Any]] = []  # token, pid, proc
    with _owned_command_lock:
        for token in tokens:
            bucket = _owned_command_procs.get(token) or {}
            for pid, proc in list(bucket.items()):
                targets.append((token, int(pid), proc))

    signaled: list[int] = []
    orphaned: list[int] = []
    me = os.getpid()
    parent = os.getppid()
    killed: list[tuple[int, int, Any]] = []
    for token, pid, proc in targets:
        if pid <= 1 or pid in (me, parent):
            with _owned_command_lock:
                bucket = _owned_command_procs.get(token)
                if bucket is not None:
                    bucket.pop(pid, None)
                    if not bucket:
                        _owned_command_procs.pop(token, None)
            continue
        try:
            alive_before = proc.poll() is None
        except Exception:
            alive_before = True
        if alive_before:
            kill_process_group(proc)
            signaled.append(pid)
        killed.append((token, pid, proc))
    # One limit for all of them: a Stop does not wait longer for more commands.
    deadline = time.monotonic() + _KILL_CONFIRM_SECONDS
    for token, pid, proc in killed:
        if not _has_ended(proc, deadline):
            orphaned.append(pid)  # It stays on the list, so the next Stop or the exit tries again.
            continue
        with _owned_command_lock:
            bucket = _owned_command_procs.get(token)
            if bucket is not None:
                bucket.pop(pid, None)
                if not bucket:
                    _owned_command_procs.pop(token, None)

    return {
        "killed": len(signaled),
        "signaled": signaled,
        "orphaned": orphaned,
    }


def resolve_timeout(env: dict | None = None) -> int | None:
    """Return the per-command timeout in seconds, or None for unbounded.

    HARNESS_COMMAND_TIMEOUT: integer seconds. 0, "none", "off", "" -> unbounded
    means the operator explicitly opted out. Unset -> DEFAULT_TIMEOUT.
    A malformed value falls back to the default (fail safe, not fail open).
    """
    env = env if env is not None else os.environ
    raw = (env.get("HARNESS_COMMAND_TIMEOUT", "") or "").strip().lower()
    if raw == "":
        return DEFAULT_TIMEOUT
    if raw in ("0", "none", "off", "unbounded", "infinite"):
        return None
    try:
        val = int(raw)
    except ValueError:
        return DEFAULT_TIMEOUT
    if val <= 0:
        return None
    return val


def resolve_hard_ceiling(env: dict | None = None) -> int | None:
    """Safety ceiling (seconds) applied when resolve_timeout returns None.

    HARNESS_COMMAND_HARD_CEILING: unset -> DEFAULT_HARD_CEILING (900).
    0 / none / off / unbounded / infinite -> None (truly unbounded).
    Malformed values fall back to DEFAULT_HARD_CEILING (fail safe).
    """
    env = env if env is not None else os.environ
    raw = (env.get("HARNESS_COMMAND_HARD_CEILING", "") or "").strip().lower()
    if raw == "":
        return DEFAULT_HARD_CEILING
    if raw in ("0", "none", "off", "unbounded", "infinite"):
        return None
    try:
        val = int(raw)
    except ValueError:
        return DEFAULT_HARD_CEILING
    if val <= 0:
        return None
    return val


def effective_command_timeout(env: dict | None = None) -> int | None:
    """Timeout actually used for run_command / batch jobs.

    Explicit HARNESS_COMMAND_TIMEOUT wins. When that is unbounded (None), the
    hard ceiling still applies unless the operator disabled it too.
    """
    env = env if env is not None else os.environ
    timeout = resolve_timeout(env)
    if timeout is not None:
        return timeout
    return resolve_hard_ceiling(env)


def model_timeout_max(env: dict | None = None) -> int | None:
    """The largest ``timeout_s`` a model can set, or None for no maximum.

    A malformed value falls back to the default (fail safe).
    """
    env = env if env is not None else os.environ
    raw = (env.get(MODEL_TIMEOUT_MAX_ENV, "") or "").strip().lower()
    if raw == "":
        return DEFAULT_MODEL_TIMEOUT_MAX
    if raw in ("0", "none", "off", "unbounded", "infinite"):
        return None
    try:
        val = int(raw)
    except ValueError:
        return DEFAULT_MODEL_TIMEOUT_MAX
    if val <= 0:
        return None
    return val


def timeout_s_ceiling(env: dict | None = None) -> int | None:
    """The longest time a ``timeout_s`` request can get, or None for no ceiling.

    Never below the operator limit, so ``timeout_s`` can always ask for as much
    time as a command gets without it. An operator who put no limit on a
    command put none on ``timeout_s``.
    """
    env = env if env is not None else os.environ
    ceiling = model_timeout_max(env)
    default = effective_command_timeout(env)
    if ceiling is None or default is None:
        return None
    return max(ceiling, default)


def foreground_command_timeout(requested: int = 0, env: dict | None = None) -> int | None:
    """Timeout for one foreground run_command.

    ``requested`` is the ``timeout_s`` of the model (0: not set). Without it
    the operator limit applies. With it the command gets that time, cut to
    ``timeout_s_ceiling``.
    """
    env = env if env is not None else os.environ
    if requested <= 0:
        return effective_command_timeout(env)
    ceiling = timeout_s_ceiling(env)
    return requested if ceiling is None else min(requested, ceiling)


def background_command_timeout(env: dict | None = None) -> int | None:
    """Timeout for a background run_command job.

    The foreground limit stops one command from holding the turn. A
    background job does not hold the turn and Stop still cancels it, so it
    runs up to the hard ceiling. A larger explicit limit or an unbounded
    setting still wins.
    """
    env = env if env is not None else os.environ
    foreground = effective_command_timeout(env)
    ceiling = resolve_hard_ceiling(env)
    if foreground is None or ceiling is None:
        return None
    return max(foreground, ceiling)


@dataclass
class CommandVerdict:
    danger: bool
    category: str   # "" when safe; else a short reason category
    reason: str     # human-readable explanation
    matched: str    # the pattern fragment that tripped it (for the UI)


# Windows catastrophic delete targets: drive root, root glob, or a top-level
# system directory (mirrors the POSIX rm -rf /etc-style boundary logic).
_WIN_SYSTEM_DIRS = (
    r"windows|program\s+files(?:\s+\(x86\))?|users|perflogs|programdata|"
    r"system32|syswow64|recovery|boot"
)
_WIN_CATASTROPHIC_TARGET = (
    r"[a-zA-Z]:(?:"
    r"\\\*"  # C:\*
    r"|\\?(?:\\(?:" + _WIN_SYSTEM_DIRS + r")(?:\\.*)?)?"  # C:\Windows, C:\, ...
    r")"
)

# ``git`` and its global options, up to the subcommand. A global option goes
# before the subcommand, so ``git -C repo push --force`` is a force push too.
_GIT_VALUE = r"""(?:"[^"\n]*"|'[^'\n]*'|[^\s"'])+"""
_GIT_COMMAND = (
    r"\bgit(?:\s+(?:"
    r"-c\s*" + _GIT_VALUE
    + r"|--(?:git-dir|work-tree|namespace|super-prefix)\s+" + _GIT_VALUE
    + r"|--[a-z][a-z-]*(?:=" + _GIT_VALUE + r")?"
    + r"|-p"
    + r"))*"
)

# The way from a download to the program that reads it, also through other programs
# (``| gunzip | sh``) and words before it (``| sudo -E bash``, ``| /usr/bin/env sh``).
_PIPE_INTO = (
    r"[^;\n]*(?<!\|)\|(?!\|)&?\s*(?:(?:\S*/)?(?:sudo|env|exec|command|nohup)\s+(?:(?:-|\w+=)\S*\s+)*)*(?:\S*/)?"
)
# Short flags of ``git push`` that can stand before another one: ``-uf`` is ``-u -f``.
# An ``o`` ends them, because its value follows: ``-fo ci.skip``.
_PUSH_FLAGS = r"[unvqdf46]*"

# Each rule: (category, human reason, compiled regex). Ordered most-severe first.
# Patterns are matched case-insensitively against the raw command string.
_RULES = [
    ("destructive-recursive-delete",
     "recursive force delete",
     # A recursive flag and a force flag in one rm command, in any order and
     # any spelling: -rf, -r -f, -f dir -R, --recursive --force, and the
     # short forms of the long flags that GNU rm accepts (--rec, --f).
     r"(?<![-\w])rm(?=\s)(?=[^\n;|&]*?\s(?:-[a-z]*r[a-z]*\b|--r[ecursiv]*\b))"
     r"(?=[^\n;|&]*?\s(?:-[a-z]*f[a-z]*\b|--f[orce]*\b))[^\n;|&]*"),
    ("destructive-recursive-delete",
     "recursive delete of the root or home folder",
     # Also with no force flag: rm asks only for a write-protected file.
     r"(?<![-\w])rm(?=\s)(?=[^\n;|&]*?\s(?:-[a-z]*r[a-z]*\b|--r[ecursiv]*\b))[^\n;|&]*?\s"
     r"[\"']?(?:/|(?:~|\$HOME|\$\{HOME\})[\"']?/?)\*?[\"']?(?=\s|[;|&]|$)"),
    ("destructive-recursive-delete",
     "recursive force delete (Windows cmd)",
     r"\brd(?:\s+/[a-z]+)+\s+" + _WIN_CATASTROPHIC_TARGET),
    ("destructive-recursive-delete",
     "recursive force delete (Windows cmd)",
     r"\brmdir(?:\s+/[a-z]+)+\s+" + _WIN_CATASTROPHIC_TARGET),
    ("destructive-recursive-delete",
     "recursive force delete (Windows cmd)",
     r"\bdel(?:\s+/[a-z]+)+\s+" + _WIN_CATASTROPHIC_TARGET),
    ("destructive-recursive-delete",
     "disk format (Windows)",
     r"\bformat\s+[a-zA-Z]:(?:\s|$)"),
    ("destructive-recursive-delete",
     "recursive force delete (PowerShell)",
     r"remove-item\b[^\n;|&`]*-(?:recurse|force)\b[^\n;|&`]*-(?:recurse|force)\b[^\n;|&`]*"
     + _WIN_CATASTROPHIC_TARGET),
    ("disk-write",
     "raw disk / filesystem write",
     r"\b(dd|mkfs|fdisk|parted|wipefs)\b|>\s*/dev/(sd|nvme|disk|rdisk)"),
    ("device-redirect",
     "redirect to a device or critical path",
     r">\s*/dev/(?!null|stdout|stderr)|>\s*/etc/|>\s*/boot/"),
    ("remote-shell",
     "remote machine access (ssh/scp/rsync to a host)",
     r"\bssh\s+[^\s]|\bscp\s+|\brsync\s+[^\n]*@[^\s]*:|\brsync\s+[^\n]*::|\bsftp\s+"),
    ("pipe-to-shell",
     "download piped directly into a shell",
     r"(?:curl|wget|fetch)\b" + _PIPE_INTO + r"(?:ba|z|k|c|fi|da)?sh\b"),
    ("pipe-to-shell",
     "download piped directly into an interpreter",
     # With a script or a module as its argument, the program reads the download as data.
     r"\b(?:curl|wget|fetch)\b" + _PIPE_INTO + r"(?:python|perl|ruby|node|php)[\d.]*"
     r"\s*(?:-\s*)?(?=[;&|\n)]|$)"),
    ("dynamic-code-exec",
     "execution of base64-decoded or dynamically evaluated content",
     r"base64\s+(-d|--decode)\s*\||\beval\s+\$\("),
    ("shell-exec-fetch",
     "shell executing a fetched command",
     r"\b(ba|z|k|c|fi|da)?sh\s+-c\s+.*(curl|wget|fetch)\b"),
    ("force-push",
     "history-rewriting git push",
     _GIT_COMMAND + r"\s+push\b[^\n]*(?:--force(?![-\w])|\s-" + _PUSH_FLAGS + r"f" + _PUSH_FLAGS + r"(?:o|(?![-\w])))"),
    ("force-push",
     "git push that overwrites or deletes remote branches",
     _GIT_COMMAND + r"\s+push\b[^\n;|&]*\s(?:--mirror\b|--prune\b|--delete\b|-" + _PUSH_FLAGS + r"d" + _PUSH_FLAGS
     + r"(?:o|(?![-\w]))|\+[\w./]|:[\w./])"),
    ("privilege-escalation",
     "privilege escalation",
     r"\bsudo\b|\bsu\s+-|\bdoas\b"),
    ("system-control",
     "service / power state change",
     r"\b(shutdown|reboot|halt|poweroff)\b|\bsystemctl\s+(stop|disable|mask)\b|\bkillall\b"),
    ("ownership-perms",
     "broad ownership or permission change",
     r"\bchmod\s+(-[a-z]*\s+)*-R\b|\bchown\s+(-[a-z]*\s+)*-R\b|\bchmod\s+777\b"),
    ("fork-bomb",
     "fork bomb",
     r":\(\)\s*\{\s*:\|:&\s*\}\s*;"),
    ("secret-exfil",
     "reading credential / key material",
     r"(cat|less|more|head|tail|cp|scp)\s+[^\n]*(\.ssh/|id_rsa|id_ed25519|\.env\b|\.aws/credentials|\.pem\b)"),
]

_COMPILED = [(cat, reason, re.compile(pat, re.IGNORECASE)) for cat, reason, pat in _RULES]

# A quoted run of plain characters: no space and no shell syntax inside.
_PLAIN_QUOTED = re.compile(r"""(['"])([A-Za-z0-9_./+=:@%,-]+)\1""")


def classify_command(command: str) -> CommandVerdict:
    """Classify a shell command. Returns a CommandVerdict; danger=True means the
    command matches an irreversible/remote/escalating pattern and should be gated
    in full-auto mode. Never raises.

    This is a best-effort, full-auto SAFETY GATE, not a sandbox. It is intended to
    catch obvious high-signal "danger" patterns, not to be a comprehensive command
    auditor resistant to adversarial obfuscation. The intentional shell=True design
    of the harness command runner is a deliberate choice; this classifier is a
    defense-in-depth hardening measure, not a primary security boundary.
    """
    cmd = (command or "").strip()
    if not cmd:
        return CommandVerdict(False, "", "", "")
    # The shell joins a line that ends in a backslash with the next one, and it
    # removes the quotes from a quoted plain word: `rm '-rf' /` runs as `rm -rf /`.
    joined = re.sub(r"\\\r?\n", "", cmd)
    for text in dict.fromkeys((cmd, joined, _PLAIN_QUOTED.sub(r"\2", joined))):
        for cat, reason, rx in _COMPILED:
            m = rx.search(text)
            if m:
                return CommandVerdict(True, cat, reason, m.group(0)[:80])
    return CommandVerdict(False, "", "", "")


def guard_destructive_command(command: str) -> CommandVerdict:
    """Classify, then keep an extra latch after a context switch.

    Safe (non-danger) commands always pass through. Classify categories
    (remote-shell, force-push, ...) win over ``context-switch-unconfirmed``.
    The latch only supplies that category when classify did not already
    name a danger class — it must not rewrite ssh/systemctl to a switch miss.
    """
    verdict = classify_command(command)
    if verdict.danger and verdict.category:
        return verdict
    if not verdict.danger:
        return verdict
    try:
        from .context_switch_guard import is_armed, snapshot
    except Exception:
        return verdict
    if not is_armed():
        return verdict
    snap = snapshot()
    pending = (snap.get("new") or snap.get("kind") or "new workspace").strip()
    return CommandVerdict(
        True,
        "context-switch-unconfirmed",
        f"destructive command blocked until the new workspace is confirmed ({pending})",
        (verdict.matched or command or "")[:80],
    )


# Known rewrites only — not a general sanitizer. First rewrite: bare force-push
# (`--force` / `-f`, but not `--force-with-lease`) → `--force-with-lease`.
# One push up to the end of its command, so the flags of the next command stay.
_GIT_PUSH = re.compile(_GIT_COMMAND + r"\s+push\b", re.IGNORECASE)
_PUSH_WORD = re.compile(r"""\s+|(?:"(?:[^"\\]|\\.)*"|'[^']*'|\\.|[^\s;|&()`"'\\])+|.""", re.DOTALL)
# The flags of one word, then the push option that can end them.
_PUSH_SHORT = re.compile("-(" + _PUSH_FLAGS + ")(o.*)?", re.DOTALL)
_PUSH_VALUE_FLAGS = ("--push-option", "--receive-pack", "--exec", "--repo")


def _push_with_lease(cmd: str, start: int) -> tuple:
    """The words of one push from *start*, with the force flag as a lease, and where they end.

    The value of an option (``-o ci.skip``) and quoted text are no flags.
    """
    out, at, is_value = [], start, False
    while at < len(cmd):
        word = _PUSH_WORD.match(cmd, at).group(0)
        if word in tuple(";|&()`") or word.isspace() and "\n" in word:
            break
        at += len(word)
        short = _PUSH_SHORT.fullmatch(word)
        if word.isspace():
            pass
        elif is_value:
            is_value = False
        else:
            is_value = word in _PUSH_VALUE_FLAGS or bool(short and short.group(2) == "o")
            if word == "--force":
                word = "--force-with-lease"
            elif short and "f" in short.group(1):
                rest = short.group(1).replace("f", "") + (short.group(2) or "")
                word = "--force-with-lease" + (f" -{rest}" if rest else "")
        out.append(word)
    return "".join(out), at


def suggested_amendment(command: str) -> str | None:
    """Return a safer rewrite for known patterns, else ``None``.

    Only encodes curated substitutions (today: force-push → force-with-lease).
    Does not invent a general command sanitizer.
    """
    cmd = command or ""
    amended, at = "", 0
    for push in _GIT_PUSH.finditer(cmd):
        if push.end() < at:
            continue
        words, end = _push_with_lease(cmd, push.end())
        amended, at = amended + cmd[at:push.end()] + words, end
    amended += cmd[at:]
    if amended == cmd:
        return None
    return amended


def smart_approve(
    command: str,
    *,
    allowlist_hit: bool = False,
    verdict: CommandVerdict | None = None,
) -> dict[str, str]:
    """Deterministic smart-approve verdict for a full-auto danger gate.

    Delegates to :func:`harness.smart_approve.smart_approve` so there is one
    precedence: allowlist hit → approve, suggested amendment → amend, else
    pending. Never auto-executes on its own.
    """
    from .smart_approve import smart_approve as _smart_approve

    return _smart_approve(
        command,
        allowlist_hit=allowlist_hit,
        verdict=verdict,
    )


def run_cancellable(
    command: str,
    *,
    cwd: str | None = None,
    timeout: int | None = None,
    cancel_event=None,
    poll_interval: float = 0.1,
    live=None,
):
    """Run a shell command that can be KILLED mid-flight by a cancel event.

    The stdlib subprocess.run(timeout=...) blocks the calling thread
    uninterruptibly: a user Stop sets a flag but the process keeps running until
    it exits or times out. With timeouts now optionally unbounded, that means
    Stop could not kill a long/infinite command. This runner instead launches the
    process in its OWN process group and polls cancel_event (and the deadline)
    while waiting, killing the owned group when either fires. On POSIX the
    hard boundary covers an unreaped leader and descendants still in its group;
    detached descendants and descendants left after leader exit are not contained.
    Windows taskkill is best effort. Killing a process cannot undo external effects.
    Spawned handles are also
    registered under ``cancel_event`` so ``BusyControlMixin.interrupt`` can
    hard-cancel owned trees immediately (registry-only; never cwd scan).

    Cancellation is EDGE-triggered, not level-triggered. cancel_event is a
    process-global flag on a shared session: a sibling stream disconnect or a
    stale interrupt from a prior turn can leave it set. If we honored a flag that
    was ALREADY set the moment this command launched, a fresh command would be
    killed instantly and mislabeled "[interrupted by user]" -- exactly the
    "every shell command dies but reads work" failure. So we snapshot the flag at
    launch and only treat a clear->set transition DURING the run as a real Stop.
    A genuine Stop that predates this command has already halted the turn's action
    loop before we get here; ignoring a pre-set flag for this one command is safe
    (the loop's own cancel check still halts the turn afterward, with the command's
    output preserved instead of destroyed).

    A runaway command's output is capped at MAX_CAPTURED_OUTPUT bytes to avoid
    exhausting memory. When the cap is hit, the process group is killed and the
    output is marked as truncated.

    ``live`` (a ``harness.command_live.LiveCommand``) gets each output chunk
    as it is read. With ``live`` the Stop owner and the time limit come from
    it on each poll, so a move to the background can change both while the
    process runs.

    Returns (output: str, exit_code: int, status: str) where status is one of
    "ok" | "cancelled" | "timeout" | "truncated" | "error". Never raises.
    """
    import time as _time
    try:
        import fcntl
    except ImportError:  # Windows: no fcntl; blocking-read fallback below applies
        fcntl = None

    # Snapshot the cancel flag BEFORE launch. A flag already set here is stale
    # (sibling-stream poison / leftover interrupt), not a stop aimed at us.
    stale_cancel = cancel_event is not None and cancel_event.is_set()
    start = _time.monotonic()

    from harness import os_sandbox
    from harness.child_env import model_child_env

    from puppetmaster import small_browser

    command, browser_note = small_browser.for_command(command, wait=False)
    spawn_command = command
    sandbox_cleanup = None
    spawn_env = model_child_env()
    try:
        plan = os_sandbox.prepare_sandbox_spawn(command, cwd=cwd)
        if plan is not None:
            spawn_command = plan.command
            sandbox_cleanup = plan.cleanup
            if plan.child_env:
                spawn_env.update(plan.child_env)
    except os_sandbox.SandboxRequiredUnavailable as exc:
        return (exc.message, -1, "error")

    try:
        # Put the child in its own process group so we can signal the entire
        # tree (shell + everything it spawned). start_new_session is POSIX-only;
        # on Windows the equivalent is the CREATE_NEW_PROCESS_GROUP flag, and
        # tree-kill goes through taskkill in kill_process_group. harness.win_console
        # then ORs CREATE_NO_WINDOW onto this flag (CREATE_NEW_PROCESS_GROUP is
        # not an explicit console choice), so run_command retains
        # CREATE_NEW_PROCESS_GROUP|CREATE_NO_WINDOW on Windows.
        group_kwargs = (
            {"start_new_session": True}
            if os.name == "posix"
            else {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP}
        )
        with _spawn_gate:
            if _exiting:
                raise RuntimeError("the process is exiting")
            proc = subprocess.Popen(
                spawn_command,
                shell=True,
                cwd=cwd,
                env=spawn_env,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
                **group_kwargs,
            )
            # Ownership key is the cancel Event (session._cancel or per-job Event).
            # Interrupt looks up the same tokens — never invents ownership by cwd.
            if live is not None:
                live.attach_proc(proc)
            else:
                register_owned_command_proc(cancel_event, proc)
    except Exception as e:
        if sandbox_cleanup is not None:
            sandbox_cleanup()
        return (f"Failed to execute command: {e}", -1, "error")

    try:
        output, code, status = _run_cancellable_wait(
            proc,
            cancel_event=cancel_event,
            stale_cancel=stale_cancel,
            timeout=timeout,
            poll_interval=poll_interval,
            start=start,
            fcntl=fcntl,
            live=live,
        )
        return (f"{output.rstrip()}\n{browser_note}" if browser_note else output, code, status)
    finally:
        if live is not None:
            live.detach_proc(proc)
        else:
            unregister_owned_command_proc(cancel_event, proc)
        if sandbox_cleanup is not None:
            sandbox_cleanup()


class _OutputPipe:
    """Decodes a command's output as its bytes arrive.

    ``TextIOWrapper.read(n)`` does not fit a live pipe. On a blocking pipe it
    waits for n characters or the end, so a background child that keeps the
    pipe open hides everything already printed. On a non-blocking pipe it takes
    "no data yet" for the end and breaks a character that arrives in two writes.
    """

    def __init__(self, stream) -> None:
        self._stream = stream
        self._raw = getattr(stream, "buffer", None)
        self._decoder = io.IncrementalNewlineDecoder(
            codecs.getincrementaldecoder("utf-8")("replace"), translate=False)

    def read(self):
        """The next text ("" for a part of a character), or None when nothing
        is there: the end of a blocking pipe, or no data yet."""
        if self._raw is None:
            return self._stream.read(65536) or None
        data = self._raw.read1(65536)
        # A lone "\r" stays: ``collapse_progress`` needs it. The decoder holds a
        # last "\r" back, so a "\r\n" never arrives in two parts.
        return self._decoder.decode(data).replace("\r\n", "\n") if data else None

    def finish(self) -> str:
        """The rest of a character that the command never completed."""
        return "" if self._raw is None else self._decoder.decode(b"", final=True)


def _nbytes(chunk) -> int:
    """UTF-8 size of a pipe chunk: the output cap counts bytes."""
    if isinstance(chunk, (bytes, bytearray)):
        return len(chunk)
    return len(chunk.encode("utf-8", "replace"))


def _run_cancellable_wait(
    proc,
    *,
    cancel_event,
    stale_cancel: bool,
    timeout: int | None,
    poll_interval: float,
    start: float,
    fcntl,
    live=None,
):
    """Poll/capture loop for an already-spawned owned command process."""
    import time as _time

    first_cancel = cancel_event
    # A flag set before launch is stale only on the first owner, and only
    # until a poll sees it clear: a set after that is a real Stop.
    stale = [stale_cancel]

    def _cancel_requested() -> bool:
        if live is not None and live.job_stopped():
            return True
        ev = live.cancel_event() if live is not None else cancel_event
        if ev is None or not ev.is_set():
            if ev is first_cancel:
                stale[0] = False
            return False
        return not (stale[0] and ev is first_cancel)

    def _current_timeout():
        return live.timeout() if live is not None else timeout

    from harness.child_env import SubmittedSecretMask
    from harness.progress_frames import collapse_progress

    mask = SubmittedSecretMask()

    def _keep(chunk) -> None:
        _keep_masked(mask.feed(chunk))

    def _keep_masked(chunk) -> None:
        if not chunk:
            return
        output_chunks.append(chunk)
        if live is not None:
            live.append(chunk.replace("\r", "\n"))

    # Set the pipe to non-blocking so we can read from it without stalling.
    nonblocking = False
    if proc.stdout and fcntl is not None:
        try:
            fd = proc.stdout.fileno()
            fl = fcntl.fcntl(fd, fcntl.F_GETFL)
            fcntl.fcntl(fd, fcntl.F_SETFL, fl | os.O_NONBLOCK)
            nonblocking = True
        except Exception:
            pass

    pipe = _OutputPipe(proc.stdout) if proc.stdout else None

    # Without a non-blocking pipe (Windows has no fcntl), an inline read()
    # blocks until the child writes -- which would starve the cancel/timeout
    # polling below and make Stop a no-op. Drain the pipe from a daemon
    # thread instead so the poll loop stays responsive.
    import queue

    _threaded_chunks = queue.Queue()
    _drain_stop = threading.Event()
    _drain_thread = None
    if pipe is not None and not nonblocking:
        def _drain_pipe():
            seen = 0
            try:
                # Past the cap the poll loop kills the command: read no more.
                while seen <= MAX_CAPTURED_OUTPUT and not _drain_stop.is_set():
                    chunk = pipe.read()
                    if chunk is None:
                        _threaded_chunks.put(pipe.finish())
                        break
                    seen += _nbytes(chunk)
                    _threaded_chunks.put(chunk)
            except Exception:
                pass
            finally:
                # Only the reader closes this stream: closing it from the
                # polling thread can block on the buffer's read lock.
                proc.stdout.close()

        _drain_thread = threading.Thread(target=_drain_pipe, daemon=True)
        _drain_thread.start()

    def _harvest() -> int:
        """Keep everything the reader thread collected; returns its size."""
        size = 0
        while True:
            try:
                chunk = _threaded_chunks.get_nowait()
            except queue.Empty:
                return size
            _keep(chunk)
            size += _nbytes(chunk)

    def _read_ready(limit: int, until: float) -> int:
        """Keep what a non-blocking pipe has now; returns its size."""
        size = 0
        try:
            while size < limit and _time.monotonic() < until:
                chunk = pipe.read()
                if chunk is None:
                    break
                _keep(chunk)
                size += _nbytes(chunk)
        except (OSError, TypeError):
            # A read from a closed or non-blocking pipe is fine.
            pass
        return size

    def _kill_group():
        kill_process_group(proc)

    output_chunks = []
    total_read = 0
    status = "ok"

    while proc.poll() is None:
        if _drain_thread is not None:
            # Reader thread owns the pipe; harvest what it has collected so far.
            total_read += _harvest()
        elif pipe is not None:
            total_read += _read_ready(65536, _time.monotonic() + poll_interval)

        if total_read > MAX_CAPTURED_OUTPUT:
            _kill_group()
            status = "truncated"
            break

        if _cancel_requested():
            _kill_group()
            status = "cancelled"
            break
        limit = _current_timeout()
        if limit is not None and (_time.monotonic() - start) >= limit:
            _kill_group()
            status = "timeout"
            break
        remaining = limit - (_time.monotonic() - start) if limit is not None else poll_interval
        _time.sleep(max(0, min(poll_interval, remaining)))

    # One final read to drain the pipe after the process has exited.
    if _drain_thread is not None:
        _drain_thread.join(timeout=2)
        _drain_stop.set()
        total_read += _harvest()
    elif pipe is not None:
        total_read += _read_ready(
            MAX_CAPTURED_OUTPUT + 1 - total_read, _time.monotonic() + 0.1)
        _keep(pipe.finish())
        proc.stdout.close()
    _keep_masked(mask.finish())

    # External Stop may have group-killed us while we slept in poll_interval.
    # Honor a clear->set cancel that outlived the child even if the loop
    # exited via poll() rather than the cancel branch.
    if status == "ok" and _cancel_requested():
        status = "cancelled"

    output = "".join(output_chunks)
    if status == "ok" and total_read > MAX_CAPTURED_OUTPUT:
        status = "truncated"

    if total_read > MAX_CAPTURED_OUTPUT or status == "truncated":
        # The cap counts UTF-8 bytes, not characters.
        output = output.encode("utf-8", "replace")[:MAX_CAPTURED_OUTPUT].decode("utf-8", "ignore")
        output = collapse_progress(output)
        output += f"\n\n[output truncated at {int(MAX_CAPTURED_OUTPUT / 1024 / 1024)} MiB cap]"
    else:
        output = collapse_progress(output)
    exit_code = proc.returncode if proc.returncode is not None else -1
    if status == "truncated":
        exit_code = -1
    elif status == "cancelled":
        output += "\n\n[interrupted by user; external effects unknown, do not retry automatically]"
        exit_code = 130
    elif status == "timeout":
        output += f"\n\n[TimeoutExpired after {_current_timeout()} seconds; external effects unknown, do not retry automatically]"
        exit_code = -1

    return (output, exit_code, status)
