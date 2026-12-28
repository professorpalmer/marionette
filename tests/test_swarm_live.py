"""Tests for swarm live GET endpoint."""
import json
import threading
import urllib.request
import urllib.error
import urllib.parse
import tempfile
import shutil
from http.server import ThreadingHTTPServer

import pytest

from test_ergonomics import isolated_server_state  # noqa: F401

pytestmark = pytest.mark.usefixtures("isolated_server_state")

def _server(tmp_state_dir):
    import harness.server as srv
    # Hermetic: prior suite cases can leave boot carry that /api/usage
    # prices but /api/swarm/live's pilot split ignores.
    srv._boot_usage_reset_for_tests()
    srv._session.state_dir = tmp_state_dir
    # Process-global pilot: drop leftover local-* before this server's polls.
    with srv._pilot._local_jobs_lock:
        srv._pilot._local_jobs.clear()
        srv._pilot._local_job_cancels.clear()

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), srv.Handler)
    port = httpd.server_address[1]
    t = threading.Thread(target=httpd.serve_forever, daemon=True)
    t.start()
    return httpd, port, srv

def _get(port, path, headers=None):
    req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", headers=headers or {}, method="GET")
    return urllib.request.urlopen(req, timeout=10)


def test_swarm_live_surfaces_local_provider_jobs():
    """Regression: provider-native workers (job_id 'local-*') run on the user's
    own key and never enter the durable store, so the swarm panel showed
    "No swarm jobs yet" while one was visibly running. They must now appear in
    /api/swarm/live and flip to a terminal state when the worker finishes."""
    tmp_dir = tempfile.mkdtemp()
    try:
        httpd, port, srv = _server(tmp_dir)
        try:
            headers = {"X-Harness-Token": srv._TOKEN}

            workspace = str(tmp_dir)
            srv._cfg.repo = workspace
            if not srv._sessions.active:
                srv._sessions.create("Swarm live test", repo=workspace, workspace_root=workspace)
            srv._sync_pilot_session_id()
            srv._pilot._register_local_job(
                "local-abc123",
                "Build the scheduler",
                cwd=workspace,
            )

            data = json.loads(_get(port, "/api/swarm/live", headers=headers).read().decode())
            live = [j for j in data["jobs"] if j.get("id") == "local-abc123"]
            assert len(live) == 1, "running local job must show in the panel"
            assert live[0]["goal"] == "Build the scheduler"
            assert "run" in live[0]["status"].lower()
            assert live[0]["tasks"] and live[0]["tasks"][0]["status"] == "running"

            srv._pilot._finish_local_job(
                "local-abc123", ok=True, summary="Applied patch", files=["a.py", "b.py"],
                tokens=12_500, est_cost_usd=0.42,
            )

            data = json.loads(_get(port, "/api/swarm/live", headers=headers).read().decode())
            done = [j for j in data["jobs"] if j.get("id") == "local-abc123"][0]
            assert done["status"] == "completed"
            assert done["tokens"] == 12_500
            assert abs(done["est_cost_usd"] - 0.42) < 1e-6
            assert done["artifacts"] and "2 files" in done["artifacts"][0]["headline"]
        finally:
            httpd.shutdown()
            httpd.server_close()
            srv._pilot._local_jobs.clear()
    finally:
        shutil.rmtree(tmp_dir)
