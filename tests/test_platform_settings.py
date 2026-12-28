"""Tests for platform adapters lock GET/POST settings and first-run defaults."""
import json
import os
import tempfile
import threading
import urllib.request
import urllib.error
from http.server import ThreadingHTTPServer

import pytest


@pytest.fixture
def temp_platform_json():
    # Create a temporary platform.json path
    tmp_dir = tempfile.mkdtemp()
    json_path = os.path.join(tmp_dir, "platform.json")
    os.environ["TEST_PLATFORM_JSON_PATH"] = json_path
    yield json_path
    # Cleanup
    if os.path.exists(json_path):
        os.remove(json_path)
    os.rmdir(tmp_dir)
    if "TEST_PLATFORM_JSON_PATH" in os.environ:
        del os.environ["TEST_PLATFORM_JSON_PATH"]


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



def test_init_respects_foreign_writer_without_marker(temp_platform_json):
    # Puppetmaster's CLI (`platform enable cursor`) historically rewrote
    # platform.json with only {"disabled": [...]}, stripping the
    # harness_initialized marker. Re-init must NOT re-apply standalone
    # defaults over a file that already carries adapter configuration --
    # that silently disabled adapters the operator just enabled, on every
    # Marionette boot.
    foreign = {"disabled": ["claude-code", "codex", "hermes", "openai"]}
    with open(temp_platform_json, "w", encoding="utf-8") as f:
        json.dump(foreign, f)

    import harness.server as srv
    srv._init_platform_lock()

    with open(temp_platform_json, "r", encoding="utf-8") as f:
        data = json.load(f)
    # cursor was enabled by the foreign writer (absent from disabled):
    # it must STAY enabled.
    assert "cursor" not in data["disabled"]
    assert set(data["disabled"]) == {"claude-code", "codex", "hermes", "openai"}



def test_post_platform_adapters_updates_lock(temp_platform_json):
    # Prepare initial platform.json
    mock_data = {
        "disabled": ["claude-code", "openai"],
        "other_key": "preserve_me",
        "harness_initialized": True
    }
    with open(temp_platform_json, "w", encoding="utf-8") as f:
        json.dump(mock_data, f)

    httpd, port, srv = _server()
    try:
        # Disable "cursor" (enabled initially)
        resp = _post(port, "/api/platform", {"name": "cursor", "enabled": False},
                     {"Content-Type": "application/json", "X-Harness-Token": srv._TOKEN})
        assert resp.status == 200
        
        # Verify the file is updated correctly and other keys are preserved
        with open(temp_platform_json, "r", encoding="utf-8") as f:
            updated_data = json.load(f)
        
        assert "cursor" in updated_data["disabled"]
        assert "claude-code" in updated_data["disabled"]
        assert "openai" in updated_data["disabled"]
        assert updated_data["other_key"] == "preserve_me"
        assert updated_data["harness_initialized"] is True

        # Enable "claude-code" (disabled initially)
        resp2 = _post(port, "/api/platform", {"name": "claude-code", "enabled": True},
                      {"Content-Type": "application/json", "X-Harness-Token": srv._TOKEN})
        assert resp2.status == 200

        with open(temp_platform_json, "r", encoding="utf-8") as f:
            updated_data2 = json.load(f)
        
        assert "claude-code" not in updated_data2["disabled"]
        assert "cursor" in updated_data2["disabled"]
        assert "openai" in updated_data2["disabled"]
        assert updated_data2["other_key"] == "preserve_me"
        assert updated_data2["harness_initialized"] is True
    finally:
        httpd.shutdown()
