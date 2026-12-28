"""Behavior that the port of the backend to another language does better."""
from __future__ import annotations

import json
import os
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from harness.autobudget import AutoBudget
from harness.mcp_http_client import HttpMcpClient
from harness.sessions import SessionStore
from test_agent_plugins import plugins_home  # noqa: F401 - a fixture
from test_blood_port_faults import _steps, session  # noqa: F401 - a fixture
from harness.local_jobs_store import local_jobs_store

KEY = "ghp_" + "Zq7Lk2Vw9Xb4" * 3
posix = pytest.mark.skipif(os.name == "nt", reason="POSIX processes")


def _ends(pid):
    """True when the process ends in some seconds. One that stays gets a kill."""
    for _ in range(50):
        state = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True).stdout.strip()
        if not state or state.startswith("Z"):
            return True
        time.sleep(0.1)
    os.kill(pid, 9)
    return False



@pytest.mark.parametrize("stop, why", [(False, "Autopilot stopped: time limit"), (True, "cancelled by the user (Stop)")])
def test_a_call_that_a_limit_or_a_stop_leaves_out_names_the_cause(session, monkeypatch, stop, why):  # noqa: F811
    from harness.conversation import ConvEvent

    call = {"id": "t1", "type": "function", "function": {"name": "run_command", "arguments": "{}"}}

    def send(*_a, **_k):
        session._history.append({"role": "assistant", "content": "", "tool_calls": [call]})
        if stop:
            session._cancel.set()
        yield ConvEvent("action_start", {"id": "a1", "kind": "run_command"})
        raise AssertionError("the step went on")

    monkeypatch.setattr(session, "send", send)
    budget = AutoBudget()
    budget.check = lambda: None if stop else ("time limit" if session._history[-1].get("tool_calls") else None)
    list(session.run_auto("find the room", budget))
    assert session._history[-1]["tool_call_id"] == "t1" and why in session._history[-1]["content"]



def test_a_cut_codegraph_text_does_not_name_a_closed_file(tmp_path, monkeypatch):
    import puppetmaster.codegraph as codegraph
    from harness.codegraph_inject import open_context

    (tmp_path / "privacy.json").write_text(json.dumps({"forbidden_patterns": ["secrets/**"]}), encoding="utf-8")
    full = "open line\n" + "x" * 3985 + "\nsecrets/plan.txt"
    monkeypatch.setattr(codegraph, "codegraph_context", lambda **_: full[:codegraph.MAX_CONTEXT_CHARS])
    text = open_context("plan", str(tmp_path), str(tmp_path))
    assert "open line" in text and "secr" not in text



def test_one_wrong_byte_does_not_hide_all_sessions(tmp_path):
    path = tmp_path / "harness_sessions.json"
    store = SessionStore(str(path))
    row = store.create("Save room", repo="/work", workspace_root="/work")
    store._save(immediate=True)
    raw = path.read_bytes()
    path.write_bytes(raw.replace(b"Save room", b"Save \xff room"))
    again = SessionStore(str(path))
    assert row["id"] in [r["id"] for r in again.rows()]



@posix
def test_a_program_of_a_cell_ends_with_the_session(tmp_path):
    from harness.ipython_kernel import PersistentPythonKernel
    k = PersistentPythonKernel(str(tmp_path))
    out = k.execute("import subprocess; p = subprocess.Popen(['sleep', '30']); print(p.pid)").output
    pid = int(out.strip().split()[-1])
    k.close()
    assert _ends(pid)



class _OpenStream(BaseHTTPRequestHandler):
    """An MCP server that answers in an event stream and keeps the stream open."""

    gone = threading.Event()

    def do_POST(self):
        ask = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        for message in ({"method": "notifications/progress"}, {"id": ask.get("id"), "result": {"text": "north"}}):
            self.wfile.write(b"data: " + json.dumps({"jsonrpc": "2.0", **message}).encode() + b"\n\n")
        self.wfile.flush()
        self.gone.wait(20)

    def log_message(self, *_a):
        pass


def test_an_open_event_stream_does_not_hold_the_answer():
    server = ThreadingHTTPServer(("127.0.0.1", 0), _OpenStream)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        client = HttpMcpClient("s", f"http://127.0.0.1:{server.server_address[1]}/mcp")
        start = time.monotonic()
        assert client.call_tool("look", {}, timeout=15) == {"text": "north"}
        assert time.monotonic() - start < 10
    finally:
        _OpenStream.gone.set()
        server.shutdown()
        server.server_close()


@posix
def test_the_list_of_workers_is_private(tmp_path):
    path = tmp_path / "swarm_local_jobs.json"
    store = local_jobs_store(str(path))
    store.write("s", [{"job_id": "local-1", "goal": "g"}])
    assert oct(path.stat().st_mode & 0o777) == "0o600"
