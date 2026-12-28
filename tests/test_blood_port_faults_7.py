"""Behavior that the port of the backend to another language does better."""
from __future__ import annotations

import json
import os
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from harness import plugin_registry as registry
from harness.autobudget import AutoBudget
from harness.local_jobs_store import local_jobs_store
from harness.mcp_http_client import HttpMcpClient
from harness.sessions import SessionStore
from harness.skill_store import SkillStore
from test_agent_plugins import plugins_home  # noqa: F401 - a fixture
from test_blood_port_faults import _steps, session  # noqa: F401 - a fixture
from test_plugin_install_transaction import prepared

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


@pytest.mark.parametrize("count", [1, 2])
def test_a_limit_of_autopilot_keeps_the_result_of_the_last_step(session, count):  # noqa: F811
    session.pilot = _steps(
        [{"kind": "run_command", "command": f"echo room-{n}"} for n in range(count)], [], [])
    budget, over = AutoBudget(), []
    budget.check = lambda: "time limit" if over else None
    events = []
    for event in session.run_auto("find the room", budget):
        events.append(event)
        if event.kind == "action_result":
            over.append(event)
    halts = [e.data["reason"] for e in events if e.kind == "auto_halt"]
    assert halts == ["time limit"] and len(over) == 1
    said = json.dumps(session._history)
    assert "room-0" in said and "room-1" not in said  # No next action and no next step.
    assert session.pilot.n == 1 and session._auto_limit == ""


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


def test_an_edit_of_a_skill_with_an_unknown_state_keeps_the_old_version(tmp_path):
    from harness.skill_store import Skill

    store = SkillStore(tmp_path / "skills")
    path = store.save(Skill(name="Rooms", description="d", body="one", state="active"))
    path.write_text(path.read_text(encoding="utf-8").replace("state: active", "state: live"), encoding="utf-8")
    skill = store.get("rooms")
    skill.body = "two"
    store.save(skill)
    assert store.list_versions("rooms") == [1] and store.get("rooms").version == 2


@posix
def test_a_hint_does_not_repeat_a_key(session):  # noqa: F811
    text = f"fatal: a branch named '{KEY}' already exists"
    session.pilot = _steps([{"kind": "run_command", "command": f"echo {text!r} >&2; exit 128"}])
    list(session.send("make the branch"))
    said = json.dumps(session._history)
    assert "pick another name" in said and KEY not in said


def test_a_cut_codegraph_text_does_not_name_a_closed_file(tmp_path, monkeypatch):
    import puppetmaster.codegraph as codegraph
    from harness.codegraph_inject import open_context

    (tmp_path / "privacy.json").write_text(json.dumps({"forbidden_patterns": ["secrets/**"]}), encoding="utf-8")
    full = "open line\n" + "x" * 3985 + "\nsecrets/plan.txt"
    monkeypatch.setattr(codegraph, "codegraph_context", lambda **_: full[:codegraph.MAX_CONTEXT_CHARS])
    text = open_context("plan", str(tmp_path), str(tmp_path))
    assert "open line" in text and "secr" not in text


def test_a_skill_with_an_unknown_state_survives_an_edit(tmp_path):
    store = SkillStore(str(tmp_path))
    root = store.root
    (root / "active").mkdir(parents=True, exist_ok=True)
    (root / "active" / "hop.md").write_text("---\nname: hop\ndescription: d\nstate: resting\n---\n\nJump.\n", encoding="utf-8")
    store.update("hop", body="Jump twice.")
    files = [p for p in root.rglob("hop.md")]
    assert files and "Jump twice." in files[0].read_text(encoding="utf-8")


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
def test_the_list_of_workers_is_private(tmp_path):
    path = tmp_path / "swarm_local_jobs.json"
    store = local_jobs_store(str(path))
    store.write("s", [{"job_id": "local-1", "goal": "g"}])
    assert oct(path.stat().st_mode & 0o777) == "0o600"


@posix
def test_the_child_of_a_checker_ends_at_the_time_limit(tmp_path):
    from harness import lsp_code_intelligence as lsp
    mark = tmp_path / "pid"
    with pytest.raises(Exception):
        lsp._run_command_capture(["sh", "-c", f"sleep 30 & echo $! > {mark}; wait"], cwd=str(tmp_path), timeout_s=1)
    pid = int(mark.read_text())
    assert _ends(pid)


def test_git_colors_do_not_hide_the_changes(tmp_path):
    from harness.checkpoint_hunks import hunk_tracker_for_store
    from harness.checkpoints import CheckpointStore

    repo = tmp_path / "r"
    repo.mkdir()
    for args in (["init", "-q"], ["config", "color.ui", "always"]):
        subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)
    (repo / "a.txt").write_bytes(b"one\n")
    tracker = hunk_tracker_for_store(CheckpointStore(str(repo), str(tmp_path / "s")))
    assert tracker.ensure_baseline()
    (repo / "a.txt").write_bytes(b"two\n")
    found = tracker.recompute()
    assert [f["path"] for f in found["files"]] == ["a.txt"], found


@posix
def test_a_program_of_a_cell_ends_with_the_session(tmp_path):
    from harness.ipython_kernel import PersistentPythonKernel
    k = PersistentPythonKernel(str(tmp_path))
    out = k.execute("import subprocess; p = subprocess.Popen(['sleep', '30']); print(p.pid)").output
    pid = int(out.strip().split()[-1])
    k.close()
    assert _ends(pid)


@pytest.mark.parametrize("fails", [False, True])
def test_a_forced_install_repairs_a_changed_plugin(plugins_home, tmp_path, monkeypatch, fails):  # noqa: F811
    source, old = prepared(tmp_path)
    installed = registry.plugins_dir() / old.id
    before = sorted(p.name for p in installed.rglob("*"))
    (installed / "extra.txt").write_text("changed", encoding="utf-8")
    if fails:
        def broken(*_a, **_k):
            raise registry.AgentPluginError("disk full")
        monkeypatch.setattr(registry.plugin_recovery, "prepare", broken)
        with pytest.raises(registry.AgentPluginError, match="disk full"):
            registry.install_from_source(str(source), force=True)
        assert (installed / "extra.txt").exists()
    else:
        assert registry.install_from_source(str(source), force=True).id == old.id
        assert sorted(p.name for p in installed.rglob("*")) == before
    assert not [p.name for p in registry.plugins_dir().iterdir() if p.name.startswith((".damaged", ".install"))]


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


def test_a_byte_order_mark_does_not_lose_the_spend_limit(tmp_path, monkeypatch):
    from harness.billing_envelope import envelope_path, load_envelope

    monkeypatch.setenv("HARNESS_STATE_DIR", str(tmp_path))
    envelope_path().write_text(json.dumps({"month": "2020-01", "cap_usd": 5}), encoding="utf-8-sig")
    assert load_envelope()["cap_usd"] == 5


def test_a_pdf_address_in_capitals_is_an_address(monkeypatch):
    from harness import web_tools

    monkeypatch.setattr(web_tools, "is_safe_url_pinned", lambda url: (False, "test", None))
    assert "unsafe URL" in web_tools.read_pdf("HTTPS://site.example.com/a.pdf")
