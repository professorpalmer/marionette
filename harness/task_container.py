"""Task container mode: the pilot works on a local mirror of a remote task container.

A benchmark can run the harness in one container and the task in another
(the PLE serve protocol). Then the task files and tools are only in the task
container, and a relay (``taskbridge.Relay``) gives this process ``exec``,
``read_file`` and ``write_file`` on it over local HTTP.

The mode keeps a local mirror of the task roots (the work directory and other
roots the caller names). Container path ``/app/x`` is local path
``<mirror>/app/x``. File tools work on the mirror unchanged, through
``paths.tool_target_path``. ``run_command`` runs in the task container: local
changes go up before the command, and container changes come down after it.

Active when ``HARNESS_TASK_RELAY_URL`` is set. ``HARNESS_TASK_MIRROR`` is the
local mirror directory and ``HARNESS_TASK_ROOTS`` the container roots
(``:``-separated, the first is the work directory). Stdlib only.
"""
from __future__ import annotations

import base64
import io
import json
import os
import re
import shlex
import tarfile
import threading
import time
import urllib.request
from typing import Dict, List, Optional, Tuple

RELAY_ENV = "HARNESS_TASK_RELAY_URL"
MIRROR_ENV = "HARNESS_TASK_MIRROR"
ROOTS_ENV = "HARNESS_TASK_ROOTS"

# A file over this size stays only in the container. Commands still see it.
MAX_FILE_BYTES = int(os.environ.get("HARNESS_TASK_MAX_FILE_BYTES", str(200 << 20)))
# The serve container has 1 GB of /tmp.
MIRROR_BUDGET_BYTES = int(os.environ.get("HARNESS_TASK_MIRROR_BUDGET", str(700 << 20)))
# read_file returns at most 10 MB, write_file takes at most 10 MB.
CHUNK = 8_000_000
# exec output past 100 KB is cut: larger output is read back as a file.
INLINE_BYTES = 60_000
# The protocol caps one exec at 600 s.
MAX_EXEC_SEC = 600
# A command with a longer limit runs detached. Each wait for it is one short exec.
DETACHED_WAIT_SEC = 10
# Relay faults in a row that a detached wait takes before it gives up.
DETACHED_MISSES = 5
SKIP_DIRS = (".git",)

_BIG = "__mn_output_in_file__"

# Tools that act on this machine, not on the task, or need the network.
HIDDEN_TOOLS = frozenset({
    "run_ipython", "run_command_batch", "search_codegraph", "query_wiki",
    "run_swarm", "run_implement", "run_parallel", "run_flow", "flow_control",
    "nested_session", "cancel_job", "web_search", "web_fetch", "lsp",
    "manage_mcp", "open_project", "relocate_session", "request_secret",
    "session_bank", "route_task", "job_findings", "search_archive",
    "read_archived_chat", "computer_use", "browser_navigate", "browser_snapshot",
    "browser_click", "browser_type", "browser_scroll", "browser_back",
    "browser_get_text", "browser_screenshot", "browser_auth_handoff",
    "browser_tabs", "browser_tab_activate", "browser_input",
    "bind_kernel", "show_kernel", "list_kernel", "clear_kernel",
})

_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def active() -> bool:
    return bool(os.environ.get(RELAY_ENV, "").strip())


def hides(name: str) -> bool:
    return active() and name in HIDDEN_TOOLS


class RelayError(RuntimeError):
    """The relay or the task container did not carry out a request."""


def _post(route: str, fields: dict, timeout: float) -> dict:
    url = "%s/%s" % (os.environ[RELAY_ENV].rstrip("/"), route)
    req = urllib.request.Request(
        url, data=json.dumps(fields).encode(), method="POST",
        headers={"Content-Type": "application/json"},
    )
    with _OPENER.open(req, timeout=timeout) as resp:
        return json.loads(resp.read())


def _exec(command: str, timeout: int = 120) -> dict:
    timeout = max(1, min(int(timeout), MAX_EXEC_SEC))
    got = _post("exec", {"command": command, "timeout_sec": timeout}, timeout + 60)
    if got.get("ok") is False:
        raise RelayError(str(got.get("error") or "exec failed"))
    return got


def _read(path: str) -> bytes:
    got = _post("read_file", {"path": path}, 300)
    if not got.get("ok"):
        raise RelayError("read_file %s: %s" % (path, got.get("error")))
    return base64.b64decode(got.get("content_b64") or "")


def _write(path: str, data: bytes) -> None:
    for start in range(0, max(len(data), 1), CHUNK):
        got = _post("write_file", {
            "path": path,
            "append": start > 0,
            "content_b64": base64.b64encode(data[start:start + CHUNK]).decode(),
        }, 300)
        if not got.get("ok"):
            raise RelayError("write_file %s: %s" % (path, got.get("error")))


Listing = Dict[str, Tuple[int, str]]  # container path -> (size, mtime text)


def _parse_listing(raw: bytes) -> Listing:
    out: Listing = {}
    for rec in raw.split(b"\0"):
        parts = rec.split(b"\t", 2)
        if len(parts) != 3:
            continue
        size, mtime, path = parts
        try:
            out[path.decode("utf-8", "surrogateescape")] = (int(size), mtime.decode())
        except ValueError:
            continue
    return out


class Mirror:
    """Local copy of the task roots, kept in step around each command."""

    def __init__(self, base: str, roots: List[str], scratch: str = "/tmp"):
        self.base = os.path.abspath(base).rstrip("/")
        # Container-side work files.
        scratch = scratch.rstrip("/")
        self._list = scratch + "/.mn-list"
        self._out = scratch + "/.mn-out"
        self._status = scratch + "/.mn-status"
        self._pid = scratch + "/.mn-pid"
        self._pull_stem = scratch + "/.mn-pull"
        self._push = scratch + "/.mn-push.tgz"
        self.roots = [r.rstrip("/") or "/" for r in roots if r]
        self.workdir = self.roots[0] if self.roots else "/"
        self.remote: Listing = {}
        self.local: Dict[str, Tuple[int, int]] = {}  # container path -> (size, mtime_ns)
        self.skipped: Dict[str, int] = {}  # container path -> size, kept only remote
        self._lock = threading.RLock()

    # ---- paths -------------------------------------------------------
    def to_local(self, container_path: str) -> str:
        if container_path == self.base or container_path.startswith(self.base + "/"):
            return container_path
        return self.base + "/" + container_path.lstrip("/")

    def to_container(self, local_path: str) -> str:
        path = os.path.abspath(local_path)
        if path == self.base:
            return "/"
        if path.startswith(self.base + "/"):
            return path[len(self.base):]
        return path

    def unmirror_text(self, text: str) -> str:
        """Container paths in place of mirror paths, for a command line.

        Only a whole path component matches: /tmp/mn-task2/x and
        /tmp/mn-task.log are other paths and stay as they are.
        """
        pattern = r"(?<![\w.~+@/-])%s(?:/|(?![\w.~+@-]))" % re.escape(self.base)
        return re.sub(pattern, "/", text)

    @property
    def local_workdir(self) -> str:
        return self.to_local(self.workdir)

    # ---- container side ----------------------------------------------
    def _list_script(self) -> str:
        finds = " ".join(
            "[ -e %s ] && find %s -xdev -name .git -prune -o -type f -printf '%%s\\t%%T@\\t%%p\\0';"
            % (shlex.quote(r), shlex.quote(r))
            for r in self.roots
        )
        return "{ %s } > %s 2>/dev/null" % (finds, self._list)

    def _list_remote(self) -> Listing:
        _exec(self._list_script() + "; true", 300)
        return _parse_listing(_read(self._list))

    def _pull(self, paths: List[str]) -> None:
        if not paths:
            return
        _write(self._pull_stem + ".list", b"\0".join(p.lstrip("/").encode("utf-8", "surrogateescape") for p in paths))
        got = _exec(
            "rm -f %s.part.* && tar -C / --null -T %s.list -czf %s.tgz && "
            "split -b %d -a 4 -d %s.tgz %s.part. && rm -f %s.tgz %s.list && ls %s.part.*"
            % (self._pull_stem, self._pull_stem, self._pull_stem, CHUNK, self._pull_stem, self._pull_stem, self._pull_stem, self._pull_stem, self._pull_stem),
            600,
        )
        if got.get("exit_code") != 0:
            raise RelayError("pull failed: %s" % (got.get("output") or "")[-2000:])
        parts = sorted(p for p in (got.get("output") or "").split() if p.startswith(self._pull_stem + ".part."))
        blob = b"".join(_read(p) for p in parts)
        _exec("rm -f %s.part.*" % self._pull_stem, 60)
        with tarfile.open(fileobj=io.BytesIO(blob), mode="r:gz") as tar:
            # tar stores a second hard link to a pulled file as a link member.
            members = [m for m in tar.getmembers() if m.isfile() or m.isdir() or m.islnk()]
            for m in members:
                m.name = m.name.lstrip("/")
                for name in (m.name, m.linkname.lstrip("/") if m.islnk() else ""):
                    if name.startswith("..") or "/../" in name:
                        raise RelayError("unsafe path in pull: %s" % name)
            if hasattr(tarfile, "data_filter"):
                tar.extractall(self.base, members=members, filter="data")
            else:
                tar.extractall(self.base, members=members)
        for p in paths:
            self._note_local(p)

    # ---- local side --------------------------------------------------
    def _note_local(self, container_path: str) -> None:
        try:
            st = os.stat(self.to_local(container_path))
        except OSError:
            self.local.pop(container_path, None)
            return
        self.local[container_path] = (st.st_size, st.st_mtime_ns)

    def _scan_local(self) -> Dict[str, Tuple[int, int]]:
        found: Dict[str, Tuple[int, int]] = {}
        for root in self.roots:
            top = self.to_local(root)
            for dirpath, dirnames, filenames in os.walk(top):
                dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS]
                for name in filenames:
                    full = os.path.join(dirpath, name)
                    try:
                        st = os.stat(full)
                    except OSError:
                        continue
                    found[self.to_container(full)] = (st.st_size, st.st_mtime_ns)
        return found

    # ---- sync --------------------------------------------------------
    def pull_all(self) -> None:
        """First copy of the task roots. Big files stay in the container."""
        with self._lock:
            for root in self.roots:
                os.makedirs(self.to_local(root), exist_ok=True)
            listing = self._list_remote()
            take: List[str] = []
            total = 0
            for path, (size, _) in sorted(listing.items(), key=lambda kv: kv[1][0]):
                if size > MAX_FILE_BYTES or total + size > MIRROR_BUDGET_BYTES:
                    self.skipped[path] = size
                    continue
                take.append(path)
                total += size
            for start in range(0, len(take), 2000):
                self._pull(take[start:start + 2000])
            self.remote = {p: v for p, v in listing.items() if p not in self.skipped}

    def sync_up(self) -> List[str]:
        """Send local changes to the container. Returns the changed paths."""
        with self._lock:
            now = self._scan_local()
            changed = [p for p, v in now.items() if self.local.get(p) != v]
            gone = [p for p in self.local if p not in now]
            if not changed and not gone:
                return []
            script = []
            if changed:
                buf = io.BytesIO()
                with tarfile.open(fileobj=buf, mode="w:gz") as tar:
                    for p in changed:
                        tar.add(self.to_local(p), arcname=p.lstrip("/"), recursive=False)
                _write(self._push, buf.getvalue())
                script.append("tar -C / -xzf %s && rm -f %s" % (self._push, self._push))
            if gone:
                script.append("rm -f -- %s" % " ".join(shlex.quote(p) for p in gone))
            got = _exec(" && ".join(script) + "; st=$?; " + self._list_script() + "; exit $st", 600)
            if got.get("exit_code") != 0:
                raise RelayError("push failed: %s" % (got.get("output") or "")[-2000:])
            self.remote = {p: v for p, v in _parse_listing(_read(self._list)).items() if p not in self.skipped}
            for p in changed:
                self.local[p] = now[p]
            for p in gone:
                self.local.pop(p, None)
            return changed + gone

    def sync_down(self, listing: Optional[Listing] = None) -> List[str]:
        """Bring container changes into the mirror. Returns the changed paths."""
        with self._lock:
            listing = self._list_remote() if listing is None else listing
            fresh: List[str] = []
            stale: List[str] = []
            for path, (size, mtime) in listing.items():
                if path in self.skipped:
                    # A skipped file comes into the mirror when it changes to a size
                    # that fits. An unchanged one (skipped by the budget) stays out.
                    if size > MAX_FILE_BYTES or size == self.skipped[path]:
                        self.skipped[path] = size
                        continue
                    del self.skipped[path]
                    fresh.append(path)
                    continue
                if self.remote.get(path) != (size, mtime):
                    if size > MAX_FILE_BYTES:
                        self.skipped[path] = size
                        if path in self.remote or path in self.local:
                            stale.append(path)  # the old copy must not read as current
                        continue
                    fresh.append(path)
            for path in [p for p in self.skipped if p not in listing]:
                del self.skipped[path]
            gone = [p for p in self.remote if p not in listing] + stale
            for start in range(0, len(fresh), 2000):
                self._pull(fresh[start:start + 2000])
            for p in gone:
                try:
                    os.remove(self.to_local(p))
                except OSError:
                    pass
                self.local.pop(p, None)
            self.remote = {p: v for p, v in listing.items() if p not in self.skipped}
            return fresh + gone

    # ---- commands ----------------------------------------------------
    def _report_script(self) -> str:
        """After ``st`` holds the exit status: list the roots, print the output, exit."""
        return (
            "%s; if [ \"$(stat -c %%s %s 2>/dev/null || echo 0)\" -le %d ]; then cat %s; "
            "else echo %s; fi; exit $st"
            % (self._list_script(), self._out, INLINE_BYTES, self._out, _BIG)
        )

    def _collect(self, got: dict) -> Tuple[str, int, str]:
        output = got.get("output") or ""
        if got.get("timed_out") or output.strip() == _BIG:
            output = self._read_output()
        if got.get("timed_out"):
            self.sync_down()
            return output, 124, "timeout"
        self.sync_down(_parse_listing(_read(self._list)))
        return output, int(got.get("exit_code", 1)), "ok"

    def _read_output(self) -> str:
        try:
            return _read(self._out).decode("utf-8", "replace")
        except RelayError as exc:
            return "[the output could not be read back: %s]" % exc

    def run(
        self, command: str, local_cwd: str, timeout: Optional[float], cancel_event=None,
    ) -> Tuple[str, int, str]:
        """Run one shell command in the task container. Same shape as run_cancellable.

        ``timeout`` None: the operator put no limit on the command.
        """
        with self._lock:
            try:
                self.sync_up()
                cwd = self.to_container(local_cwd or self.local_workdir)
                body = self.unmirror_text(command)
                if timeout is None or timeout > MAX_EXEC_SEC:
                    return self._run_detached(cwd, body, timeout, cancel_event)
                script = (
                    "{ cd %s && bash -c %s; } > %s 2>&1 < /dev/null; st=$?; %s"
                    % (shlex.quote(cwd), shlex.quote(body), self._out, self._report_script())
                )
                return self._collect(_exec(script, int(max(1, timeout))))
            except Exception as exc:  # a relay fault goes back to the model as output
                return "the task container could not be reached: %s" % exc, 1, "error"

    def _run_detached(
        self, cwd: str, body: str, timeout: Optional[float], cancel_event,
    ) -> Tuple[str, int, str]:
        """Run a command whose limit is longer than one exec can last, or that has no limit.

        The command starts in its own session in the container, with no pipe
        to the exec that started it, and writes its exit status to a file.
        Short execs wait for that file. A stop or the deadline kills the session.
        """
        # A flag that is set before the start is not a stop of this command
        # (the same rule as run_cancellable).
        stale_cancel = cancel_event is not None and cancel_event.is_set()
        inner = (
            "trap '' HUP; { cd %s && bash -c %s; } > %s 2>&1 < /dev/null; "
            "echo $? > %s.tmp; mv %s.tmp %s"
            % (shlex.quote(cwd), shlex.quote(body), self._out, self._status, self._status, self._status)
        )
        got = _exec(
            "rm -f %s %s; if command -v setsid >/dev/null 2>&1; then s=setsid; else s=; fi; "
            "$s bash -c %s > /dev/null 2>&1 < /dev/null & echo $! > %s"
            % (self._status, self._pid, shlex.quote(inner), self._pid),
            60,
        )
        if got.get("exit_code") != 0:
            raise RelayError("the command did not start: %s" % (got.get("output") or "")[-2000:])
        deadline = None if timeout is None else time.monotonic() + timeout
        ended = "timeout"
        misses = 0
        while True:
            if cancel_event is not None and cancel_event.is_set() and not stale_cancel:
                ended = "cancelled"
                break
            left = DETACHED_WAIT_SEC if deadline is None else deadline - time.monotonic()
            if left <= 0:
                break
            wait = int(max(1, min(DETACHED_WAIT_SEC, left)))
            try:
                got = _exec(
                    "i=0; while [ ! -e %s ] && [ $i -lt %d ]; do sleep 1; i=$((i+1)); done; [ -e %s ]"
                    % (self._status, wait, self._status),
                    wait + 30,
                )
            except Exception:
                misses += 1
                if misses > DETACHED_MISSES:
                    self._kill_detached()
                    raise
                time.sleep(2)
                continue
            misses = 0
            if got.get("exit_code") == 0:
                ended = "ok"
                break
        if ended != "ok" and self._kill_detached() and ended == "timeout":
            ended = "ok"  # it ended between the last wait and the kill
        if ended != "ok":
            output = self._read_output()
            self.sync_down()
            return output, 124 if ended == "timeout" else -1, ended
        return self._collect(_exec(
            "st=$(cat %s 2>/dev/null); st=${st:-1}; %s" % (self._status, self._report_script()), 300,
        ))

    def _kill_detached(self) -> bool:
        """Kill the detached command. True when it ended by itself before the kill."""
        try:
            got = _exec(
                "if [ -e %s ]; then echo ended; else p=$(cat %s 2>/dev/null); "
                "[ -n \"$p\" ] && { kill -KILL -- -$p; pkill -KILL -P $p; kill -KILL $p; } "
                "> /dev/null 2>&1; true; fi" % (self._status, self._pid),
                60,
            )
        except Exception:
            return False
        return (got.get("output") or "").strip() == "ended"

    def summary(self) -> str:
        lines = [
            "TASK CONTAINER: this workspace is a mirror of a separate task container.",
            "- Use container paths (for example %s/...). Shell commands run in the container, "
            "with cwd %s. Each command is a new shell." % (self.workdir, self.workdir),
            "- File tools edit the mirror. Edits reach the container before the next command "
            "and when the turn ends. Files that commands write come back to the mirror.",
            "- There is no network in the container.",
        ]
        if self.skipped:
            big = ", ".join("%s (%s)" % (p, _size_text(s)) for p, s in sorted(self.skipped.items())[:10])
            lines.append("- Only in the container (too large to mirror): %s" % big)
        return "\n".join(lines)


def _size_text(size: int) -> str:
    if size < 1 << 20:
        return "%.1f KB" % (size / 1024)
    return "%.1f MB" % (size / 1048576)


_MIRROR: Optional[Mirror] = None
_MIRROR_LOCK = threading.Lock()


def mirror() -> Mirror:
    global _MIRROR
    with _MIRROR_LOCK:
        if _MIRROR is None:
            base = os.environ.get(MIRROR_ENV) or "/tmp/mn-task"
            roots = [r for r in (os.environ.get(ROOTS_ENV) or "/app").split(":") if r]
            _MIRROR = Mirror(base, roots)
        return _MIRROR


def reset_for_tests() -> None:
    global _MIRROR
    with _MIRROR_LOCK:
        _MIRROR = None
