"""Upload endpoint + run-with-images param: integration against a live server
instance on an ephemeral port. Uses the stub driver and a fake vision sidecar so
no keys are needed."""
import json
import os
import sys
import urllib.request
from contextlib import contextmanager


from http_server_support import (
    harness_http_server,
)

_SERVE_THREAD_NAME = "test-upload-httpd"
_HTTP_TIMEOUT = 15.0 if sys.platform == "win32" else 10.0


@contextmanager
def _upload_http_server():
    """Configure stub driver, reload harness.server, start ephemeral HTTP server."""
    os.environ["HARNESS_DRIVER"] = "stub-oracle-v2"
    os.environ["HARNESS_BUDGET"] = "2"
    import importlib
    import harness.server as srv
    importlib.reload(srv)

    with harness_http_server(srv, thread_name=_SERVE_THREAD_NAME) as running:
        yield running


def _multipart(field, filename, data, ctype="image/png"):
    boundary = "----harnessboundary"
    body = (
        f"--{boundary}\r\n"
        f'Content-Disposition: form-data; name="{field}"; filename="{filename}"\r\n'
        f"Content-Type: {ctype}\r\n\r\n"
    ).encode() + data + f"\r\n--{boundary}--\r\n".encode()
    return body, f"multipart/form-data; boundary={boundary}"


def test_upload_then_config_roundtrip():
    with _upload_http_server() as (srv, port):
        base = f"http://127.0.0.1:{port}"
        _cfg_req = urllib.request.Request(
            base + "/api/config",
            headers={"X-Harness-Token": srv._TOKEN},
            method="GET",
        )
        cfg = json.load(urllib.request.urlopen(_cfg_req, timeout=_HTTP_TIMEOUT))
        assert cfg["driver"] == "stub-oracle-v2"
        png = bytes.fromhex(
            "89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c4"
            "890000000a49444154789c6360000002000154a24f3f0000000049454e44ae426082"
        )
        body, ctype = _multipart("file", "x.png", png)
        req = urllib.request.Request(
            base + "/api/upload",
            data=body,
            headers={"Content-Type": ctype, "X-Harness-Token": srv._TOKEN},
            method="POST",
        )
        res = json.load(urllib.request.urlopen(req, timeout=_HTTP_TIMEOUT))
        assert res["saved"] and res["saved"][0]["path"].endswith(".png")
        assert os.path.exists(res["saved"][0]["path"])


_PNG = bytes.fromhex(
    "89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c4"
    "890000000a49444154789c6360000002000154a24f3f0000000049454e44ae426082"
)
_BOUNDARY = "----harnessboundary"



def test_save_upload_rejects_exe_and_extensionless(tmp_path):
    from harness.api.files import save_upload

    body, ctype = _multipart("file", "payload.exe", b"MZ", "application/octet-stream")
    status, payload = save_upload(body, ctype, str(tmp_path))
    assert status == 400
    assert payload.get("saved") == []
    assert "cannot be attached" in (payload.get("error") or "")

    body, ctype = _multipart(
        "file", "authority-spoof", b"not an image", "application/octet-stream"
    )
    status, payload = save_upload(body, ctype, str(tmp_path))
    assert status == 400
    assert not any(
        str(item.get("path") or "").endswith(".png")
        for item in payload.get("saved") or []
    )
