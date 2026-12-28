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



def test_exit_code_passes_through(container):
    _, mirror = container
    mirror.pull_all()
    _, code, status = mirror.run("exit 3", mirror.local_workdir, 60)
    assert (code, status) == (3, "ok")


def _short_exec_cap(monkeypatch, cap):
    """One exec lasts at most ``cap`` s here, as 600 s does in the protocol."""
    monkeypatch.setattr(task_container, "MAX_EXEC_SEC", cap)
    monkeypatch.setattr(task_container, "DETACHED_WAIT_SEC", 1)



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
