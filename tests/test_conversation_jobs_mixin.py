"""ConversationJobsMixin: await/apply, provider-worker background, swarm drain."""

import json
import subprocess
from unittest.mock import patch

from harness.config import HarnessConfig
from harness.conversation import ConversationalSession


def test_background_job_applies_patch_to_worker_repo(tmp_path):
    subprocess.run(["git", "init"], cwd=tmp_path, check=True)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=tmp_path, check=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=tmp_path, check=True)

    file_path = tmp_path / "hello.txt"
    file_path.write_text("Hello World\n")
    subprocess.run(["git", "add", "hello.txt"], cwd=tmp_path, check=True)
    subprocess.run(["git", "commit", "-m", "initial commit"], cwd=tmp_path, check=True)

    active_repo = tmp_path / "active"
    subprocess.run(["git", "init", str(active_repo)], check=True)
    cfg = HarnessConfig()
    cfg.repo = str(active_repo)
    session = ConversationalSession(cfg)
    assert session._tokens_used == 0

    mock_artifacts = [
        {
            "type": "patch",
            "payload": {
                "files": ["hello.txt"],
                "unified_diff": (
                    "diff --git a/hello.txt b/hello.txt\n"
                    "--- a/hello.txt\n"
                    "+++ b/hello.txt\n"
                    "@@ -1,1 +1,2 @@\n"
                    " Hello World\n"
                    "+Hello New World\n"
                ),
            },
            "tokens_in": 100,
            "tokens_out": 50,
        }
    ]

    original_run = subprocess.run

    def mock_subprocess_run(cmd, *args, **kwargs):
        is_await = isinstance(cmd, list) and any(arg == "await" for arg in cmd)
        is_artifacts = isinstance(cmd, list) and any(arg == "artifacts" for arg in cmd)
        if is_await:
            return subprocess.CompletedProcess(cmd, 0, stdout="Awaiting complete", stderr="")
        if is_artifacts:
            return subprocess.CompletedProcess(
                cmd, 0, stdout=json.dumps(mock_artifacts), stderr=""
            )
        return original_run(cmd, *args, **kwargs)

    with patch("subprocess.run", side_effect=mock_subprocess_run):
        session._run_swarm_background(
            "job_mixin_char_001", "cross-repo edit", target_repo=str(tmp_path),
        )
        res = session._swarm_results.get_nowait()["result"]

    assert res["job_id"] == "job_mixin_char_001"
    assert res["applied"] is True
    assert res["files"] == ["hello.txt"]
    assert res["tokens_in"] == 100
    assert res["tokens_out"] == 50
    assert "Applied patch" in res["summary"]
    assert res["error"] is None
    assert session._tokens_used == 150
    assert file_path.read_text() == "Hello World\nHello New World\n"
    assert not (active_repo / "hello.txt").exists()
