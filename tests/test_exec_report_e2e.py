"""A real `harness exec` run on a scripted loopback pilot writes the report.

The pilot loop, the file tools and run_command are real. Only the model is a
script: step 1 writes a test file, step 2 runs pytest on it, step 3 answers.
No network and no keys.
"""
from __future__ import annotations

import http.server
import json
import shlex
import subprocess
import sys
import threading

import pytest

from harness import exec_cmd
from harness.local_model_manager import LocalModelManager, reset_manager_for_tests

TEST_FILE = "def add(a, b):\n    return a + b\n\n\ndef test_add():\n    assert add(2, 3) == 5\n"


def _script():
    # The interpreter path can hold a space ("Application Support").
    # run_command uses shell=True: cmd.exe on Windows reads only double quotes.
    exe = subprocess.list2cmdline([sys.executable]) if sys.platform == "win32" else shlex.quote(sys.executable)
    check = "%s -m pytest -q -p no:cacheprovider test_add.py" % exe
    return [
        ("write_file", {"path": "test_add.py", "content": TEST_FILE}),
        ("run_command", {"command": check}),
    ]


class _Pilot(http.server.BaseHTTPRequestHandler):
    script: list = []

    def do_POST(self):
        req = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)))
        step = sum(1 for m in req.get("messages") or [] if m.get("role") == "tool")
        if step < len(self.script):
            name, args = self.script[step]
            delta = {"role": "assistant", "content": None, "tool_calls": [{
                "index": 0, "id": "call_%d" % step, "type": "function",
                "function": {"name": name, "arguments": json.dumps(args)}}]}
            finish = "tool_calls"
        else:
            delta = {"role": "assistant", "content": "Done."}
            finish = "stop"
        usage = {"prompt_tokens": 1000, "completion_tokens": 50, "total_tokens": 1050}
        if req.get("stream"):
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            for chunk in (
                {"choices": [{"index": 0, "delta": delta, "finish_reason": None}]},
                {"choices": [{"index": 0, "delta": {}, "finish_reason": finish}], "usage": usage},
            ):
                chunk.update({"id": "x", "object": "chat.completion.chunk", "model": "mock"})
                self.wfile.write(("data: %s\n\n" % json.dumps(chunk)).encode())
            self.wfile.write(b"data: [DONE]\n\n")
            return
        message = dict(delta)
        for call in message.get("tool_calls") or []:
            call.pop("index", None)
        body = json.dumps({"id": "x", "object": "chat.completion", "model": "mock", "usage": usage,
                           "choices": [{"index": 0, "finish_reason": finish, "message": message}]}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


@pytest.fixture
def pilot(tmp_path, monkeypatch):
    monkeypatch.setenv("HARNESS_STATE_DIR", str(tmp_path / "state"))
    _Pilot.script = _script()
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Pilot)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    reset_manager_for_tests()
    mgr = LocalModelManager(root=str(tmp_path / "local-models"), catalog={
        "version": 1, "models": [],
        "runtime": {"id": "llama.cpp", "release": "t", "binary": "llama-server", "assets": {}}})
    state = mgr._state()
    state["externals"] = [{
        "id": "loop", "vendor": "", "base_url": "http://127.0.0.1:%d/v1" % server.server_address[1],
        "models": ["mock"], "selected_model": "mock", "healthy": True, "has_key": False,
        "kind": "loopback", "requires_key": False}]
    mgr._save(state)
    monkeypatch.setattr("harness.local_model_manager.get_manager", lambda: mgr)
    yield
    server.shutdown()
    reset_manager_for_tests()


def test_real_exec_run_writes_the_report(pilot, tmp_path, capsys):
    repo = tmp_path / "repo"
    repo.mkdir()
    out = tmp_path / "out"
    out.mkdir()

    code = exec_cmd.run_exec([
        "Write test_add.py with an add function and a test, then run pytest.",
        "--repo", str(repo), "--pilot", "local:loop/mock", "--context-window", "32000",
        "--events", str(out / "events.jsonl"),
    ])

    err = capsys.readouterr().err
    assert code == 0, err
    assert (repo / "test_add.py").read_text() == TEST_FILE
    report = json.loads((out / "report.json").read_text())
    assert report["verdict"] == "checked", report
    assert report["files_changed"] == ["test_add.py"]
    assert report["checked_after_last_edit"]["exit_code"] == 0
    assert report["checks"][0]["command"].endswith("test_add.py")
    assert (out / "report.md").exists()
    assert "harness exec: verdict checked" in err
    # Shown with `pytest -s` as the live proof of the feature.
    print(err.strip().splitlines()[-1])
    print(json.dumps(report, indent=2))
