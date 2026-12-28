"""@folder mention: bounded listing, workspace confinement, truncation honesty."""
from __future__ import annotations

import os
import tempfile
import threading
import urllib.request
from http.server import ThreadingHTTPServer
from unittest.mock import MagicMock, patch



def _server():
    import harness.server as srv

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), srv.Handler)
    port = httpd.server_address[1]
    t = threading.Thread(target=httpd.serve_forever, daemon=True)
    t.start()
    return httpd, port, srv


def _get(port, path, headers=None):
    req = urllib.request.Request(
        f"http://127.0.0.1:{port}{path}", headers=headers or {}, method="GET"
    )
    return urllib.request.urlopen(req, timeout=60)



def test_workspace_files_folder_cap_is_flagged(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from harness.api.files import FileServices, get_workspace_files

    monkeypatch.setenv("HARNESS_WORKSPACE_FOLDERS_CAP", "2")
    (tmp_path / "aaa").mkdir()
    (tmp_path / "bbb").mkdir()
    (tmp_path / "ccc").mkdir()
    (tmp_path / "aaa" / "f.txt").write_text("x", encoding="utf-8")
    svc = FileServices(
        cfg=SimpleNamespace(repo=str(tmp_path)),
        sessions=None,
        upload_dir=str(tmp_path),
    )
    code, data = get_workspace_files(svc)
    assert code == 200
    assert data["folders_truncated"] is True
    assert data["folders_total"] == 3
    assert data["folders_capped"] == 2
    assert data["folders"] == ["aaa", "bbb"]



def test_at_folder_resolution_on_send(owned_server):

    with tempfile.TemporaryDirectory() as tmpdir:
        real_tmp = os.path.realpath(tmpdir)
        pkg = os.path.join(real_tmp, "pkg")
        os.makedirs(pkg)
        open(os.path.join(pkg, "one.py"), "w").write("ONE")
        open(os.path.join(pkg, "two.py"), "w").write("TWO")

        mock_pilot = owned_server._pilot
        mock_pilot.send = MagicMock(side_effect=lambda *_a, **_k: (_ for _ in ()))
        mock_pilot.drain_swarm_results = MagicMock(return_value=[])

        with patch("harness.server._pilot", mock_pilot), patch(
            "harness.server._pilot_preflight", return_value=None
        ):
            httpd, port, srv_inst = _server()
            try:
                srv_inst._cfg.repo = real_tmp
                headers = {
                    "Content-Type": "application/json",
                    "X-Harness-Token": srv_inst._TOKEN,
                }
                assert srv_inst._runners.get(srv_inst._sessions.active) is mock_pilot

                res = _get(
                    port,
                    "/api/chat?message=Look+at+@folder:pkg",
                    headers,
                )
                while True:
                    line = res.readline().decode()
                    if not line or '{"kind": "done"}' in line or '{"kind": "error"' in line:
                        break

                mock_pilot.send.assert_called_once()
                sent_msg = mock_pilot.send.call_args[0][0]
                receipt, = mock_pilot.input_receipts()
                assert receipt["original_text"] == "Look at @folder:pkg"
                assert mock_pilot.send.call_args.kwargs["input_id"] == receipt["id"]
                assert sent_msg != receipt["original_text"]
                assert "Referenced folders:" in sent_msg
                assert "--- Folder: pkg ---" in sent_msg
                assert "pkg/one.py" in sent_msg
                assert "pkg/two.py" in sent_msg
                assert "Look at @folder:pkg" in sent_msg
                # Bounded listing — file contents are NOT dumped
                assert "ONE" not in sent_msg
            finally:
                httpd.shutdown()


def test_at_folder_resolution_confinement(owned_server):

    with tempfile.TemporaryDirectory() as tmpdir:
        real_tmp = os.path.realpath(tmpdir)
        mock_pilot = owned_server._pilot
        mock_pilot.send = MagicMock(side_effect=lambda *_a, **_k: (_ for _ in ()))
        mock_pilot.drain_swarm_results = MagicMock(return_value=[])

        with patch("harness.server._pilot", mock_pilot), patch(
            "harness.server._pilot_preflight", return_value=None
        ), patch(
            "puppetmaster.codegraph.codegraph_available", return_value=False
        ):
            httpd, port, srv_inst = _server()
            try:
                srv_inst._cfg.repo = real_tmp
                headers = {
                    "Content-Type": "application/json",
                    "X-Harness-Token": srv_inst._TOKEN,
                }
                assert srv_inst._runners.get(srv_inst._sessions.active) is mock_pilot

                res = _get(
                    port,
                    "/api/chat?message=@folder:../outside",
                    headers,
                )
                while True:
                    line = res.readline().decode()
                    if not line or '{"kind": "done"}' in line or '{"kind": "error"' in line:
                        break

                sent_msg = mock_pilot.send.call_args[0][0]
                receipt, = mock_pilot.input_receipts()
                assert receipt["original_text"] == "@folder:../outside"
                assert mock_pilot.send.call_args.kwargs["input_id"] == receipt["id"]
                assert sent_msg != receipt["original_text"]
                assert "Referenced folders:" in sent_msg
                assert "--- Folder: ../outside ---" in sent_msg
                assert "... skipped: not found in workspace" in sent_msg
                assert "@folder:../outside" in sent_msg or "outside" in sent_msg
            finally:
                httpd.shutdown()
