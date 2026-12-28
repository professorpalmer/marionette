"""@file mention: quoted spaced paths, confinement, truncation/IO honesty."""
from __future__ import annotations

import os
import tempfile
import threading
import urllib.parse
import urllib.request
from http.server import ThreadingHTTPServer
from unittest.mock import MagicMock, patch

from harness.mention_context import (
    read_file_mention,
)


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
    return urllib.request.urlopen(req, timeout=10)



def test_read_file_mention_truncation_honesty():
    with tempfile.TemporaryDirectory() as tmpdir:
        path = os.path.join(tmpdir, "big.txt")
        payload = ("x" * (50 * 1024 + 100)).encode("utf-8")
        with open(path, "wb") as fh:
            fh.write(payload)
        block, added = read_file_mention(path, "big.txt", total_size=0)
        assert "--- File: big.txt ---" in block
        assert "truncated" in block
        assert "50KB per-file cap" in block
        assert added == 50 * 1024
        assert "x" * 50 in block



def test_at_file_quoted_spaced_path_on_send(owned_server):
    with tempfile.TemporaryDirectory() as tmpdir:
        real_tmp = os.path.realpath(tmpdir)
        spaced = os.path.join(real_tmp, "cool file.txt")
        with open(spaced, "w") as fh:
            fh.write("SPACED CONTENTS")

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

                msg = '  Look at @"cool file.txt"\n\t'
                res = _get(
                    port,
                    "/api/chat?message=" + urllib.parse.quote(msg),
                    headers,
                )
                while True:
                    line = res.readline().decode()
                    if not line or '{"kind": "done"}' in line or '{"kind": "error"' in line:
                        break

                mock_pilot.send.assert_called_once()
                sent_msg = mock_pilot.send.call_args[0][0]
                receipt, = mock_pilot.input_receipts()
                assert receipt["original_text"] == msg
                assert mock_pilot.send.call_args.kwargs["input_id"] == receipt["id"]
                assert sent_msg != receipt["original_text"]
                assert "Referenced files:" in sent_msg
                assert "--- File: cool file.txt ---" in sent_msg
                assert "SPACED CONTENTS" in sent_msg
                assert 'Look at @"cool file.txt"' in sent_msg
            finally:
                httpd.shutdown()


def test_at_file_confinement_rejects_outside(owned_server):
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
                    "/api/chat?message=" + urllib.parse.quote('@"../outside"'),
                    headers,
                )
                while True:
                    line = res.readline().decode()
                    if not line or '{"kind": "done"}' in line or '{"kind": "error"' in line:
                        break

                sent_msg = mock_pilot.send.call_args[0][0]
                receipt, = mock_pilot.input_receipts()
                assert receipt["original_text"] == '@"../outside"'
                assert mock_pilot.send.call_args.kwargs["input_id"] == receipt["id"]
                assert sent_msg != receipt["original_text"]
                # Path-like outside tokens get an honest File skip — never silent,
                # and never treated as a CodeGraph symbol name.
                assert "Referenced files:" in sent_msg
                assert "--- File: ../outside ---" in sent_msg
                assert "... skipped: not found in workspace" in sent_msg
                assert "Referenced symbols:" not in sent_msg
            finally:
                httpd.shutdown()



def test_read_file_mention_refuses_a_forbidden_name_with_sealed_data():
    with tempfile.TemporaryDirectory() as tmpdir:
        from harness.privacy_paths import save_forbidden_patterns

        save_forbidden_patterns(["*.pem"], state_dir=tmpdir)
        block, added = read_file_mention(
            os.path.join(tmpdir, "blob"), "prod.pem", total_size=0, state_dir=tmpdir, data=b"PRIVATE KEY\n")
        assert added == 0
        assert "PRIVATE KEY" not in block
