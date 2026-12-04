"""Task container mode: a local mirror kept in step with a relay-driven container.

The fake relay runs each request on this machine, so "container" paths are
real temp paths. The container scripts need GNU find, stat and split.
"""
from __future__ import annotations

import base64
import json
import os
import platform
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from harness import task_container
from harness.task_container import Mirror

pytestmark = pytest.mark.skipif(
    platform.system() != "Linux", reason="container scripts need GNU find, stat and split"
)


class _Relay(BaseHTTPRequestHandler):
    workdir = "/"

    def log_message(self, *args):
        pass

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        route = self.path.rsplit("/", 1)[-1]
        if route == "exec":
            try:
                proc = subprocess.run(
                    ["bash", "-c", body["command"]], cwd=self.workdir,
                    capture_output=True, timeout=body.get("timeout_sec") or 120,
                )
                out = {"exit_code": proc.returncode, "timed_out": False, "truncated": False,
                       "output": (proc.stdout + proc.stderr).decode("utf-8", "replace")[:100_000]}
            except subprocess.TimeoutExpired:
                out = {"exit_code": 124, "timed_out": True, "truncated": False, "output": ""}
        elif route == "read_file":
            try:
                with open(body["path"], "rb") as fh:
                    data = fh.read()
                out = {"ok": True, "content_b64": base64.b64encode(data).decode(), "size": len(data)}
            except OSError as exc:
                out = {"ok": False, "error": str(exc)}
        else:
            os.makedirs(os.path.dirname(body["path"]), exist_ok=True)
            with open(body["path"], "ab" if body.get("append") else "wb") as fh:
                fh.write(base64.b64decode(body["content_b64"]))
            out = {"ok": True}
        raw = json.dumps(out).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)


@pytest.fixture
def container(tmp_path, monkeypatch):
    app = tmp_path / "ct" / "app"
    (app / "docs").mkdir(parents=True)
    (app / "docs" / "spec.txt").write_text("beam W12x26\n")
    (app / "calc.py").write_text("print(6 * 7)\n")
    scratch = tmp_path / "ct" / "tmp"
    scratch.mkdir()
    _Relay.workdir = str(app)
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Relay)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setenv(task_container.RELAY_ENV, "http://127.0.0.1:%d/tok" % server.server_port)
    mirror = Mirror(str(tmp_path / "mirror"), [str(app)], scratch=str(scratch))
    yield app, mirror
    server.shutdown()


def test_pull_all_copies_the_task_roots(container):
    app, mirror = container
    mirror.pull_all()
    local = mirror.to_local(str(app / "docs" / "spec.txt"))
    assert open(local).read() == "beam W12x26\n"
    assert mirror.to_container(local) == str(app / "docs" / "spec.txt")


def test_command_runs_remote_and_its_files_come_back(container):
    app, mirror = container
    mirror.pull_all()
    out, code, status = mirror.run("mkdir -p out && python3 calc.py > out/answer.txt; echo done", mirror.local_workdir, 60)
    assert (code, status) == (0, "ok") and "done" in out
    assert open(mirror.to_local(str(app / "out" / "answer.txt"))).read() == "42\n"


def test_local_edit_reaches_the_next_command(container):
    app, mirror = container
    mirror.pull_all()
    with open(mirror.to_local(str(app / "calc.py")), "w") as fh:
        fh.write("print(2 + 2)\n")
    out, code, _ = mirror.run("python3 calc.py", mirror.local_workdir, 60)
    assert code == 0 and out.strip() == "4"
    assert (app / "calc.py").read_text() == "print(2 + 2)\n"


def test_deletes_go_both_ways(container):
    app, mirror = container
    mirror.pull_all()
    os.remove(mirror.to_local(str(app / "calc.py")))
    mirror.run("rm docs/spec.txt", mirror.local_workdir, 60)
    assert not (app / "calc.py").exists()
    assert not os.path.exists(mirror.to_local(str(app / "docs" / "spec.txt")))


def test_mirror_paths_in_a_command_become_container_paths(container):
    app, mirror = container
    mirror.pull_all()
    out, code, _ = mirror.run("cat %s" % mirror.to_local(str(app / "docs" / "spec.txt")), mirror.local_workdir, 60)
    assert code == 0 and "W12x26" in out


def test_large_output_is_read_back_whole(container):
    _, mirror = container
    mirror.pull_all()
    out, code, _ = mirror.run("python3 -c \"print('x' * 300000)\"", mirror.local_workdir, 60)
    assert code == 0 and len(out.strip()) == 300000


def test_exit_code_passes_through(container):
    _, mirror = container
    mirror.pull_all()
    _, code, status = mirror.run("exit 3", mirror.local_workdir, 60)
    assert (code, status) == (3, "ok")


def _short_exec_cap(monkeypatch, cap):
    """One exec lasts at most ``cap`` s here, as 600 s does in the protocol."""
    monkeypatch.setattr(task_container, "MAX_EXEC_SEC", cap)
    monkeypatch.setattr(task_container, "DETACHED_WAIT_SEC", 1)


def test_a_command_past_the_exec_cap_runs_in_one_call(container, monkeypatch):
    app, mirror = container
    mirror.pull_all()
    _short_exec_cap(monkeypatch, 2)
    out, code, status = mirror.run(
        "sleep 4; echo made > made.txt; echo sim done; exit 7", mirror.local_workdir, 30,
    )
    assert (out.strip(), code, status) == ("sim done", 7, "ok")
    assert open(mirror.to_local(str(app / "made.txt"))).read() == "made\n"


def test_a_command_with_no_limit_runs_until_it_ends(container, monkeypatch):
    _, mirror = container
    mirror.pull_all()
    _short_exec_cap(monkeypatch, 2)
    out, code, status = mirror.run("sleep 4; echo sim done; exit 7", mirror.local_workdir, None)
    assert (out.strip(), code, status) == ("sim done", 7, "ok")


def test_a_detached_command_is_killed_at_its_deadline(container, monkeypatch):
    app, mirror = container
    mirror.pull_all()
    _short_exec_cap(monkeypatch, 2)
    out, code, status = mirror.run(
        "echo started; sleep 6; echo late > late.txt", mirror.local_workdir, 3,
    )
    assert (out.strip(), code, status) == ("started", 124, "timeout")
    time.sleep(4.5)
    assert not (app / "late.txt").exists()


def test_stop_kills_a_detached_command(container, monkeypatch):
    app, mirror = container
    mirror.pull_all()
    _short_exec_cap(monkeypatch, 2)
    cancel = threading.Event()
    threading.Timer(1.0, cancel.set).start()
    started = time.monotonic()
    out, code, status = mirror.run(
        "echo started; sleep 8; echo late > late.txt", mirror.local_workdir, 30, cancel_event=cancel,
    )
    assert (out.strip(), code, status) == ("started", -1, "cancelled")
    assert time.monotonic() - started < 6
    time.sleep(8.5 - (time.monotonic() - started))
    assert not (app / "late.txt").exists()


def test_tool_paths_and_tools_in_container_mode(container, monkeypatch):
    app, mirror = container
    from harness.paths import tool_target_path
    from harness.tool_discovery import core_visible_names, is_lazy_activatable_name

    monkeypatch.setattr(task_container, "_MIRROR", mirror)
    assert tool_target_path("/app/x.md", "/repo") == mirror.base + "/app/x.md"
    assert tool_target_path("x.md", "/repo") == "/repo/x.md"
    names = core_visible_names()
    assert "run_command" in names and "read_file" in names
    assert not names & task_container.HIDDEN_TOOLS
    assert not is_lazy_activatable_name("web_fetch")


def test_off_without_a_relay(monkeypatch):
    monkeypatch.delenv(task_container.RELAY_ENV, raising=False)
    from harness.paths import tool_target_path
    from harness.tool_discovery import is_lazy_activatable_name

    assert tool_target_path("/app/x.md", "/repo") == "/app/x.md"
    assert is_lazy_activatable_name("web_fetch")
