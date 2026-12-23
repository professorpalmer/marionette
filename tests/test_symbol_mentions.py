import contextlib
import os
import json
import tempfile
import urllib.request
import urllib.error
import threading
from http.server import ThreadingHTTPServer
from unittest.mock import patch, MagicMock

import pytest


def _server():
    import harness.server as srv
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), srv.Handler)
    port = httpd.server_address[1]
    t = threading.Thread(target=httpd.serve_forever, daemon=True)
    t.start()
    return httpd, port, srv


def _get(port, path, headers=None):
    req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", headers=headers or {}, method="GET")
    return urllib.request.urlopen(req, timeout=10)


def test_symbols_endpoint_basic():
    httpd, port, srv = _server()
    try:
        try:
            _get(port, "/api/workspace/symbols?q=foo")
            assert False, "Should have returned 403"
        except urllib.error.HTTPError as e:
            assert e.code == 403

        headers = {
            "Content-Type": "application/json",
            "X-Harness-Token": srv._TOKEN
        }

        with tempfile.TemporaryDirectory() as tmpdir:
            real_tmp = os.path.realpath(tmpdir)
            srv._cfg.repo = real_tmp

            with patch("puppetmaster.codegraph.codegraph_available", return_value=True), \
                 patch("puppetmaster.codegraph.codegraph_ready", return_value=True), \
                 patch("puppetmaster.codegraph.codegraph_query") as mock_query:
                
                mock_query.return_value = {
                    "ok": True,
                    "stdout": json.dumps([
                        {
                            "node": {
                                "name": "my_foo_function",
                                "kind": "function",
                                "filePath": "src/main.py",
                                "startLine": 10,
                                "endLine": 15
                            }
                        }
                    ])
                }

                res = _get(port, "/api/workspace/symbols?q=foo", headers)
                assert res.status == 200
                data = json.loads(res.read().decode())
                assert "symbols" in data
                assert len(data["symbols"]) == 1
                sym = data["symbols"][0]
                assert sym["name"] == "my_foo_function"
                assert sym["kind"] == "function"
                assert sym["path"] == "src/main.py"
                assert sym["line"] == 10

                mock_query.assert_called_once_with(search="foo", cwd=real_tmp, limit=20)

    finally:
        httpd.shutdown()


def test_symbols_endpoint_error_handling():
    httpd, port, srv = _server()
    try:
        headers = {
            "Content-Type": "application/json",
            "X-Harness-Token": srv._TOKEN
        }

        with tempfile.TemporaryDirectory() as tmpdir:
            real_tmp = os.path.realpath(tmpdir)
            srv._cfg.repo = real_tmp

            srv._cfg.repo = None
            res_none = _get(port, "/api/workspace/symbols?q=foo", headers)
            assert res_none.status == 200
            data_none = json.loads(res_none.read().decode())
            assert data_none["symbols"] == []

            srv._cfg.repo = real_tmp

            with patch("puppetmaster.codegraph.codegraph_available", return_value=True), \
                 patch("puppetmaster.codegraph.codegraph_ready", return_value=True), \
                 patch("puppetmaster.codegraph.codegraph_query", side_effect=ValueError("Test crash")):
                
                res = _get(port, "/api/workspace/symbols?q=foo", headers)
                assert res.status == 200
                data = json.loads(res.read().decode())
                assert data["symbols"] == []
                assert "error" in data
                assert "Test crash" in data["error"]

    finally:
        httpd.shutdown()


def test_at_symbol_resolution_on_send(owned_server, monkeypatch):
    import harness.server as srv
    from unittest.mock import patch, MagicMock
    
    with tempfile.TemporaryDirectory() as tmpdir:
        real_tmp = os.path.realpath(tmpdir)
        srv._cfg.repo = real_tmp

        file_path = os.path.join(real_tmp, "src/math.py")
        os.makedirs(os.path.dirname(file_path), exist_ok=True)
        with open(file_path, "w") as f:
            f.write("\n" * 9)
            f.write("def myfunc():\n")
            f.write("    return 42\n")

        mock_pilot = owned_server._pilot
        monkeypatch.setattr(mock_pilot, "send", MagicMock())
        monkeypatch.setattr(mock_pilot, "drain_swarm_results", MagicMock())
        mock_pilot.send.return_value = []
        mock_pilot.drain_swarm_results.return_value = []
        
        with patch("harness.server._pilot_preflight", return_value=None), \
             patch("puppetmaster.codegraph.codegraph_available", return_value=True), \
             patch("puppetmaster.codegraph.codegraph_ready", return_value=True), \
             patch("puppetmaster.codegraph.codegraph_query") as mock_query:

            mock_query.return_value = {
                "ok": True,
                "stdout": json.dumps([
                    {
                        "node": {
                            "name": "myfunc",
                            "kind": "function",
                            "filePath": "src/math.py",
                            "startLine": 10,
                            "endLine": 12
                        }
                    }
                ])
            }

            httpd, port, srv_inst = _server()
            try:
                srv_inst._cfg.repo = real_tmp
                headers = {
                    "Content-Type": "application/json",
                    "X-Harness-Token": srv_inst._TOKEN
                }

                res = _get(port, "/api/chat?message=Check+out+@symbol:myfunc", headers)
                
                # Consume line by line until we hit 'done'
                while True:
                    line = res.readline().decode()
                    if not line or '{"kind": "done"}' in line or '{"kind": "error"' in line:
                        break

                mock_pilot.send.assert_called_once()
                sent_msg = mock_pilot.send.call_args[0][0]
                
                assert "Referenced symbols:" in sent_msg
                assert "--- Symbol: myfunc (src/math.py:10) ---" in sent_msg
                assert "def myfunc():" in sent_msg
                assert "return 42" in sent_msg
                assert "Check out @symbol:myfunc" in sent_msg

            finally:
                httpd.shutdown()


_OUTSIDE_HIT = {
    "ok": True,
    "stdout": json.dumps([
        {
            "node": {
                "name": "outside_func",
                "kind": "function",
                "filePath": "../outside.py",
                "startLine": 1,
                "endLine": 5
            }
        }
    ])
}


@pytest.mark.parametrize(
    ("symbol", "ready", "query_patch", "expected"),
    [
        pytest.param(
            "outside_func", True, {"return_value": _OUTSIDE_HIT},
            [
                "--- Symbol: outside_func ---",
                "... skipped: symbol file not found in workspace",
                "@symbol:outside_func",
            ],
            id="confinement",
        ),
        pytest.param(
            "MissingThing", True, {"return_value": {"ok": True, "stdout": "[]"}},
            [
                "--- Symbol: MissingThing ---",
                "... skipped: no matching symbol in CodeGraph",
            ],
            id="empty_hits",
        ),
        pytest.param(
            "private_func", True, {"return_value": {"ok": True, "stdout": json.dumps([{"node": {
                "name": "private_func", "filePath": "secrets/keys.py", "startLine": 1, "endLine": 1,
            }}])}},
            ["--- Symbol: private_func ---", "... skipped:", "blocked for security"],
            id="privacy",
        ),
        pytest.param(
            "NotReadyYet", False, None,
            ["--- Symbol: NotReadyYet ---", "... skipped:", "not ready"],
            id="not_ready",
        ),
        pytest.param(
            "BoomSym", True, {"side_effect": RuntimeError("cg boom")},
            ["--- Symbol: BoomSym ---", "... failed to read: cg boom"],
            id="exception",
        ),
    ],
)
def test_at_symbol_miss_honesty(owned_server, monkeypatch, symbol, ready, query_patch, expected):
    """A symbol that does not resolve must append a Symbol note (never silent)."""
    import harness.server as srv

    with tempfile.TemporaryDirectory() as tmpdir:
        real_tmp = os.path.realpath(tmpdir)
        srv._cfg.repo = real_tmp
        monkeypatch.setenv("MARIONETTE_FORBIDDEN_PATTERNS", json.dumps(["secrets/"]))
        os.makedirs(os.path.join(real_tmp, "secrets"))
        with open(os.path.join(real_tmp, "secrets", "keys.py"), "w") as f:
            f.write("PRIVATE_BODY = 1\n")
        mock_pilot = owned_server._pilot
        monkeypatch.setattr(mock_pilot, "send", MagicMock())
        monkeypatch.setattr(mock_pilot, "drain_swarm_results", MagicMock())
        mock_pilot.send.return_value = []
        mock_pilot.drain_swarm_results.return_value = []

        with contextlib.ExitStack() as stack:
            stack.enter_context(patch("harness.server._pilot_preflight", return_value=None))
            stack.enter_context(
                patch("puppetmaster.codegraph.codegraph_available", return_value=True)
            )
            stack.enter_context(
                patch("puppetmaster.codegraph.codegraph_ready", return_value=ready)
            )
            if query_patch is not None:
                stack.enter_context(
                    patch("puppetmaster.codegraph.codegraph_query", **query_patch)
                )

            httpd, port, srv_inst = _server()
            try:
                srv_inst._cfg.repo = real_tmp
                headers = {
                    "Content-Type": "application/json",
                    "X-Harness-Token": srv_inst._TOKEN,
                }

                res = _get(port, f"/api/chat?message=@symbol:{symbol}", headers)
                while True:
                    line = res.readline().decode()
                    if not line or '{"kind": "done"}' in line or '{"kind": "error"' in line:
                        break

                sent_msg = mock_pilot.send.call_args[0][0]
                assert "Referenced symbols:" in sent_msg
                for text in expected:
                    assert text in sent_msg
                assert "PRIVATE_BODY" not in sent_msg
            finally:
                httpd.shutdown()


def test_at_path_like_missing_file_skip_before_symbol_search(owned_server, monkeypatch):
    """Missing path-like @tokens get a File skip — not a silent symbol fallthrough."""
    with tempfile.TemporaryDirectory() as tmpdir:
        real_tmp = os.path.realpath(tmpdir)
        mock_pilot = owned_server._pilot
        monkeypatch.setattr(mock_pilot, "send", MagicMock())
        monkeypatch.setattr(mock_pilot, "drain_swarm_results", MagicMock())
        mock_pilot.send.return_value = []
        mock_pilot.drain_swarm_results.return_value = []

        with patch("harness.server._pilot_preflight", return_value=None), \
             patch("puppetmaster.codegraph.codegraph_available") as mock_avail, \
             patch("puppetmaster.codegraph.codegraph_query") as mock_query:

            mock_avail.return_value = True

            httpd, port, srv_inst = _server()
            try:
                srv_inst._cfg.repo = real_tmp
                headers = {
                    "Content-Type": "application/json",
                    "X-Harness-Token": srv_inst._TOKEN,
                }

                res = _get(
                    port,
                    "/api/chat?message=@path/to/missing.ts",
                    headers,
                )
                while True:
                    line = res.readline().decode()
                    if not line or '{"kind": "done"}' in line or '{"kind": "error"' in line:
                        break

                sent_msg = mock_pilot.send.call_args[0][0]
                assert "Referenced files:" in sent_msg
                assert "--- File: path/to/missing.ts ---" in sent_msg
                assert "... skipped: not found in workspace" in sent_msg
                assert "Referenced symbols:" not in sent_msg
                mock_query.assert_not_called()
            finally:
                httpd.shutdown()
