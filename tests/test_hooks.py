import os
import json
import shutil
import subprocess
import tempfile
import threading
import urllib.request
import urllib.error
from http.server import ThreadingHTTPServer



def _server():
    import harness.server as srv
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), srv.Handler)
    port = httpd.server_address[1]
    t = threading.Thread(target=httpd.serve_forever, daemon=True)
    t.start()
    return httpd, port, srv



def _post(port, path, body, headers):
    req = urllib.request.Request(f"http://127.0.0.1:{port}{path}",
                                 data=json.dumps(body).encode(),
                                 headers=headers, method="POST")
    return urllib.request.urlopen(req, timeout=10)



def test_hook_added_over_http_actually_executes():
    """Regression: /api/hooks/add used to store a string run_hooks always skipped."""
    import harness.hooks as hk

    import shlex
    import sys

    tmp_dir = tempfile.mkdtemp()
    original = hk._HOOKS_JSON
    hk._HOOKS_JSON = os.path.join(tmp_dir, "hooks.json")
    out_file = os.path.join(tmp_dir, "added_hook_ran.txt")
    script = os.path.join(tmp_dir, "probe.py")
    with open(script, "w", encoding="utf-8") as f:
        f.write("open(%r, 'w').write('ran')\n" % out_file)
    argv = [sys.executable, script]
    # A real UI command is one string; the server is what must turn it into argv.
    command = (shlex.join(argv) if os.name == "posix"
               else subprocess.list2cmdline(argv))
    httpd, port, srv = _server()
    try:
        hk.save_hooks([])
        headers = {"Content-Type": "application/json", "X-Harness-Token": srv._TOKEN}
        resp = _post(port, "/api/hooks/add", {"event": "preRun", "command": command}, headers)
        assert resp.status == 200
        added = json.loads(resp.read().decode())
        assert added["command"] == argv

        outcomes = hk.run_hooks("preRun", {"probe": "1"})
        assert outcomes == [{"id": added["id"], "status": "executed"}], outcomes
        with open(out_file, "r", encoding="utf-8") as f:
            assert f.read() == "ran"
    finally:
        httpd.shutdown()
        hk._HOOKS_JSON = original
        shutil.rmtree(tmp_dir, ignore_errors=True)



def test_legacy_string_hook_requires_both_opt_ins(monkeypatch, tmp_path):
    import harness.hooks as hk

    calls = []
    original_json = hk._HOOKS_JSON
    hk._HOOKS_JSON = str(tmp_path / "hooks.json")
    hook = {
        "id": "h-legacy",
        "event": "preRun",
        "command": "echo legacy",
        "enabled": True,
        "legacy_shell": True,
    }
    hk.save_hooks([hook])

    def fake_run(cmd, **kwargs):
        calls.append((cmd, kwargs.get("shell")))
        return type("Result", (), {"returncode": 0, "stdout": "", "stderr": ""})()

    monkeypatch.setattr(hk.subprocess, "run", fake_run)
    monkeypatch.delenv("HARNESS_ALLOW_LEGACY_SHELL_HOOKS", raising=False)
    try:
        assert hk.run_hooks("preRun", {}) == [{"id": "h-legacy", "status": "skipped"}]
        assert calls == []
        monkeypatch.setenv("HARNESS_ALLOW_LEGACY_SHELL_HOOKS", "1")
        assert hk.run_hooks("preRun", {}) == [{"id": "h-legacy", "status": "executed"}]
    finally:
        hk._HOOKS_JSON = original_json

    assert len(calls) == 1
    assert calls[0][1] is False
    expected_tail = ["-c", "echo legacy"] if os.name == "posix" else ["/c", "echo legacy"]
    assert calls[0][0][-2:] == expected_tail
