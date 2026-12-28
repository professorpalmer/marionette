"""Tests for settings GET/POST endpoints."""
import json
import threading
import urllib.request
import urllib.error
from http.server import ThreadingHTTPServer

import pytest


def _server():
    import harness.server as srv
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), srv.Handler)
    port = httpd.server_address[1]
    t = threading.Thread(target=httpd.serve_forever, daemon=True)
    t.start()
    return httpd, port, srv


def _get(port, path, headers=None):
    h = dict(headers or {})
    if "X-Harness-Token" not in h:
        import harness.server as _srv
        h["X-Harness-Token"] = _srv._TOKEN
    req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", headers=h, method="GET")
    return urllib.request.urlopen(req, timeout=10)


def _post(port, path, body, headers):
    req = urllib.request.Request(f"http://127.0.0.1:{port}{path}",
                                 data=json.dumps(body).encode(),
                                 headers=headers, method="POST")
    return urllib.request.urlopen(req, timeout=10)


def _post_and_check_persisted(port, srv, state_dir, key, value, env_var, env_value):
    """POST one setting, then check the response, GET, env var, and env_settings.json."""
    import os

    post_resp = _post(
        port,
        "/api/settings",
        {key: value},
        {"Content-Type": "application/json", "X-Harness-Token": srv._TOKEN},
    )
    assert post_resp.status == 200
    posted = json.loads(post_resp.read().decode())[key]
    assert posted == value and type(posted) is type(value)
    fetched = json.loads(_get(port, "/api/settings").read().decode())[key]
    assert fetched == value and type(fetched) is type(value)
    assert os.environ.get(env_var) == env_value
    env_path = os.path.join(str(state_dir), "env_settings.json")
    assert os.path.exists(env_path)
    with open(env_path, encoding="utf-8") as f:
        persisted = json.load(f)
    assert persisted[env_var] == env_value
    return env_path



@pytest.mark.parametrize(
    ("key", "env_var", "default", "value", "restore"),
    [
        pytest.param(
            "reasoning_effort", "HARNESS_CODEX_REASONING_EFFORT", None, "xhigh", "low",
            id="reasoning_effort",
        ),
        pytest.param(
            "swarm_reasoning_effort", "HARNESS_SWARM_REASONING_EFFORT", "auto", "low", "auto",
            id="swarm_reasoning_effort",
        ),
    ],
)
def test_settings_post_persists_reasoning_effort(
    tmp_path, monkeypatch, key, env_var, default, value, restore,
):
    monkeypatch.setenv("HARNESS_STATE_DIR", str(tmp_path))
    if default is not None:
        monkeypatch.delenv(env_var, raising=False)
    httpd, port, srv = _server()
    try:
        if default is not None:
            assert json.loads(_get(port, "/api/settings").read().decode())[key] == default

        _post_and_check_persisted(port, srv, tmp_path, key, value, env_var, value)

        if key == "reasoning_effort":
            config = json.loads(_get(port, "/api/config").read().decode())
            assert config[key] == value

        restore_resp = _post(
            port,
            "/api/settings",
            {key: restore},
            {"Content-Type": "application/json", "X-Harness-Token": srv._TOKEN},
        )
        assert restore_resp.status == 200
    finally:
        httpd.shutdown()
