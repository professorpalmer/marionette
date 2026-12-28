"""Tests for OMP-inspired internal URI read surfaces."""
from __future__ import annotations

import json
import os
import subprocess
import tempfile

import pytest

from harness.config import HarnessConfig
from harness.conversation import ConversationalSession
from harness.job_scoping import job_label_for_session, stamp_task_payload
from harness.internal_uri import (
    InternalUriContext,
    InternalUriError,
    resolve_internal_uri,
    search_internal_uris,
)
from harness.pilot import PilotAction
from puppetmaster.models import AgentRun, Artifact, ArtifactType, Task
from puppetmaster.store_factory import create_store


def _seed_store(state_dir: str, session_id: str = "sess-uri") -> dict[str, str]:
    store = create_store("sqlite", state_dir)
    store.init()
    job = store.create_job(
        "Find routing regressions in harness",
        label=job_label_for_session(session_id),
    )
    task = Task(
        job_id=job.id,
        role="conflict-auditor",
        instruction="scan",
        payload=stamp_task_payload({}, session_id=session_id),
    )
    store.save_task(task)
    run = AgentRun(
        job_id=job.id,
        task_id=task.id,
        role="conflict-auditor",
        worker_id="worker-alpha",
    )
    store.save_run(run)
    artifact = Artifact(
        job_id=job.id,
        task_id=task.id,
        type=ArtifactType.FINDING,
        created_by=run.worker_id,
        payload={"claim": "Router drops rejected alternatives on Windows", "detail": "parity gap"},
        confidence=0.91,
        evidence=["store/router.py"],
    )
    store.save_artifact(artifact)
    return {
        "job_id": job.id,
        "task_id": task.id,
        "run_id": run.id,
        "artifact_id": artifact.id,
    }


def _git(repo: str, *args: str) -> None:
    subprocess.run(["git", "-C", repo, *args], check=True, capture_output=True, text=True)


def _repo_with_merge_conflict() -> tuple[str, str]:
    repo = tempfile.mkdtemp(prefix="conflict-uri-")
    _git(repo, "init", "-q")
    _git(repo, "config", "user.name", "Test")
    _git(repo, "config", "user.email", "t@example.com")

    base_branch = subprocess.check_output(
        ["git", "-C", repo, "branch", "--show-current"],
        text=True,
    ).strip()

    conflict_path = os.path.join(repo, "src", "module.py")
    os.makedirs(os.path.dirname(conflict_path), exist_ok=True)
    with open(conflict_path, "w", encoding="utf-8") as fh:
        fh.write("base line\n")

    _git(repo, "add", "src/module.py")
    _git(repo, "commit", "-qm", "base")

    _git(repo, "checkout", "-q", "-b", "feature")
    with open(conflict_path, "w", encoding="utf-8") as fh:
        fh.write("feature line\n")
    _git(repo, "add", "src/module.py")
    _git(repo, "commit", "-qm", "feature edit")

    _git(repo, "checkout", "-q", base_branch)
    with open(conflict_path, "w", encoding="utf-8") as fh:
        fh.write("main line\n")
    _git(repo, "add", "src/module.py")
    _git(repo, "commit", "-qm", "main edit")

    merge = subprocess.run(
        ["git", "-C", repo, "merge", "feature"],
        capture_output=True,
        text=True,
    )
    assert merge.returncode != 0
    return repo, "src/module.py"



class TestInternalUriResolution:
    @pytest.fixture()
    def seeded(self):
        state_dir = tempfile.mkdtemp(prefix="internal-uri-state-")
        ids = _seed_store(state_dir)
        ctx = InternalUriContext(state_dir=state_dir, repo=None)
        return state_dir, ids, ctx

    def test_agent_field_read(self, seeded):
        _, ids, ctx = seeded
        role = resolve_internal_uri(
            f"agent://{ids['job_id']}/{ids['run_id']}/role", ctx
        )
        assert role.content.strip() == "conflict-auditor"

        worker = resolve_internal_uri(
            f"agent://{ids['job_id']}/{ids['run_id']}/worker_id", ctx
        )
        assert worker.content.strip() == "worker-alpha"

    def test_uri_session_cut_hides_other_owned_session(self, tmp_path):
        state_dir = str(tmp_path)
        mine = _seed_store(state_dir, session_id="sess-a")
        other = _seed_store(state_dir, session_id="sess-b")
        ctx = InternalUriContext(state_dir=state_dir, session_id="sess-a")
        listing = resolve_internal_uri("job://", ctx)
        assert mine["job_id"] in listing.content
        assert other["job_id"] not in listing.content
        resolve_internal_uri(f"job://{mine['job_id']}", ctx)
        resolve_internal_uri(f"artifact://{mine['job_id']}/{mine['artifact_id']}", ctx)
        with pytest.raises(InternalUriError, match="not found"):
            resolve_internal_uri(f"job://{other['job_id']}", ctx)
        with pytest.raises(InternalUriError, match="not found"):
            resolve_internal_uri(f"artifact://{other['job_id']}/{other['artifact_id']}", ctx)
        with pytest.raises(InternalUriError, match="not found"):
            resolve_internal_uri(f"agent://{other['job_id']}", ctx)
        assert other["job_id"] not in search_internal_uris("routing regressions", ctx, scheme="job")


class TestConflictUri:
    @pytest.fixture()
    def conflict_repo(self):
        repo, rel = _repo_with_merge_conflict()
        try:
            yield repo, rel
        finally:
            import shutil
            shutil.rmtree(repo, ignore_errors=True)

    def test_conflict_detail_and_dry_run(self, conflict_repo):
        repo, rel = conflict_repo
        ctx = InternalUriContext(state_dir="", repo=repo)

        detail = resolve_internal_uri(f"conflict://{rel}", ctx)
        body = json.loads(detail.content)
        assert body["unmerged"] is True
        assert body["regions"]

        dry_ours = resolve_internal_uri(
            f"conflict://resolve/{rel}?strategy=ours", ctx
        )
        assert "dry-run only" in " ".join(dry_ours.notes)
        assert "main line" in dry_ours.content
        assert "feature line" not in dry_ours.content

        dry_theirs = resolve_internal_uri(
            f"conflict://resolve/{rel}?strategy=theirs", ctx
        )
        assert "feature line" in dry_theirs.content
        assert "main line" not in dry_theirs.content

        # Dry-run must not modify the working tree.
        with open(os.path.join(repo, rel), "r", encoding="utf-8") as fh:
            on_disk = fh.read()
        assert "<<<<<<<" in on_disk


class TestToolDispatchIntegration:
    def test_read_file_resolves_internal_uri(self):
        state_dir = tempfile.mkdtemp(prefix="internal-uri-tool-")
        ids = _seed_store(state_dir)
        cfg = HarnessConfig(state_dir=state_dir, repo="")
        session = ConversationalSession(cfg)

        act = PilotAction(
            kind="read_file",
            path=f"artifact://{ids['job_id']}/{ids['artifact_id']}/payload/claim",
        )
        ok, status, val = session._do_read_file(act)
        assert ok
        assert status == "success"
        assert "Router drops rejected alternatives" in val

    def test_list_dir_on_internal_uri_directory(self):
        state_dir = tempfile.mkdtemp(prefix="internal-uri-tool-")
        ids = _seed_store(state_dir)
        cfg = HarnessConfig(state_dir=state_dir, repo="")
        session = ConversationalSession(cfg)

        act = PilotAction(kind="list_dir", path="job://")
        ok, status, val = session._do_list_dir(act)
        assert ok
        assert status == "success"
        assert ids["job_id"] in val

    def test_search_state_dispatch_returns_job_hit(self):
        state_dir = tempfile.mkdtemp(prefix="internal-uri-tool-")
        _seed_store(state_dir)
        cfg = HarnessConfig(state_dir=state_dir, repo="")
        session = ConversationalSession(cfg)

        act = PilotAction(kind="search_state", query="routing regressions")
        ok, status, val = session._do_search_state(act)
        assert ok
        assert status == "success"
        assert "job://" in val
        assert "routing regressions" in val.lower()


class TestLocalSidecarUri:
    def _write_local_jobs(self, state_dir: str, jobs: list[dict]) -> None:
        path = os.path.join(state_dir, "swarm_local_jobs.json")
        with open(path, "w", encoding="utf-8") as fh:
            json.dump({"jobs": jobs}, fh)

    def test_local_artifact_read_redacts_secrets(self, tmp_path):
        state_dir = str(tmp_path)
        self._write_local_jobs(state_dir, [{
            "id": "local-secret",
            "goal": "probe sidecar",
            "session_id": "sess-a",
            "cwd": str(tmp_path),
            "artifacts": [{
                "type": "verification",
                "headline": "worker output",
                "token": "super-secret",
            }],
        }])
        ctx = InternalUriContext(state_dir=state_dir, repo=str(tmp_path), session_id="sess-a")
        result = search_internal_uris("worker output", ctx, scheme="artifact")
        assert "artifact://" in result
        artifact_uri = result.splitlines()[0].split("\t", 1)[0]
        payload = json.loads(resolve_internal_uri(artifact_uri, ctx).content)
        assert "token" not in payload
        assert payload["headline"] == "worker output"

    def test_local_artifact_rejects_extra_and_unsafe_field_segments(self, tmp_path):
        state_dir = str(tmp_path)
        self._write_local_jobs(state_dir, [{
            "id": "local-fields",
            "goal": "safe artifact fields",
            "session_id": "sess-a",
            "cwd": str(tmp_path),
            "artifacts": [{"id": "stable-id", "type": "finding", "headline": "safe"}],
        }])
        ctx = InternalUriContext(state_dir=state_dir, repo=str(tmp_path), session_id="sess-a")
        with pytest.raises(InternalUriError, match="requires job_id/artifact_id"):
            resolve_internal_uri(
                "artifact://local-fields/stable-id/headline/ignored",
                ctx,
            )
        with pytest.raises(InternalUriError, match="invalid artifact field"):
            resolve_internal_uri(
                "artifact://local-fields/stable-id/unsafe%20field",
                ctx,
            )

    def test_local_search_finds_job_goal(self, tmp_path):
        state_dir = str(tmp_path)
        self._write_local_jobs(state_dir, [{
            "id": "local-search-me",
            "goal": "browser guard parity",
            "session_id": "sess-a",
            "cwd": str(tmp_path),
        }])
        ctx = InternalUriContext(state_dir=state_dir, repo=str(tmp_path), session_id="sess-a")
        result = search_internal_uris("browser guard", ctx, scheme="job")
        assert "job://local-search-me" in result
