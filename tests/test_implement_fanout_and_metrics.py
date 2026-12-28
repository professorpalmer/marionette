from __future__ import annotations

"""Fan-out guard + worktree seed + local-job routing previews."""

from pathlib import Path

from harness.implement_guards import (
    check_implement_workspace,
    check_oversized_single_file_rewrite,
    is_home_or_ephemeral_workspace,
    is_preflight_worker_error,
)
import tempfile
from harness.implement_guards import (
    check_implement_workspace,
    check_oversized_single_file_rewrite,
    extract_goal_paths,
    is_home_or_ephemeral_workspace,
    is_preflight_worker_error,
    looks_like_analysis_only_goal,
    max_single_file_rewrite_lines,
)



def test_oversized_rewrite_refused(tmp_path, monkeypatch):
    monkeypatch.setenv("HARNESS_IMPLEMENT_MAX_FILE_LINES", "50")
    monkeypatch.setenv("HARNESS_IMPLEMENT_FANOUT_GUARD", "1")
    big = tmp_path / "huge.py"
    big.write_text("\n".join(f"line {i}" for i in range(200)), encoding="utf-8")
    msg = check_oversized_single_file_rewrite(
        f"REWRITE the file {big.name} completely from scratch",
        str(tmp_path),
    )
    assert msg is not None
    assert "REFUSED" in msg
    assert "huge.py" in msg



def test_check_implement_workspace_refuses_non_git(tmp_path, monkeypatch):
    monkeypatch.setenv("HARNESS_IMPLEMENT_GIT_GUARD", "1")
    bare = tmp_path / "not-a-repo"
    bare.mkdir()
    msg = check_implement_workspace(str(bare), goal="edit foo.py")
    assert msg is not None
    assert "REFUSED" in msg
    assert "not a git repository" in msg.lower()



def test_check_implement_workspace_refuses_home(tmp_path, monkeypatch):
    monkeypatch.setenv("HARNESS_IMPLEMENT_GIT_GUARD", "1")
    home = tmp_path / "pmharness" / "home"
    home.mkdir(parents=True)
    # Norm path contains /pmharness/home so is_home_or_ephemeral_workspace trips.
    assert is_home_or_ephemeral_workspace(str(home))
    msg = check_implement_workspace(
        str(home),
        goal="compare Ashita and Windower directory trees",
    )
    assert msg is not None
    assert "Marionette Home" in msg
    assert "analysis-only" in msg.lower() or "run_command" in msg



def test_is_preflight_worker_error():
    assert is_preflight_worker_error("not a git repo: C:\\Users\\x\\.pmharness\\home")
    assert is_preflight_worker_error("REFUSED: workspace is Marionette Home")
    assert not is_preflight_worker_error("no changes produced")



def test_seed_baseline_excludes_seeded_files_from_finalize(tmp_path):
    """Seeded untracked diagnostics must not appear as worker files_changed."""
    import subprocess
    from harness.edit_engines import finalize_worktree_patch
    from harness.worktree_seed import commit_seed_baseline, seed_worktree_from_goal
    from harness.worktrees import add_worktree, remove_worktree

    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-b", "main"], cwd=repo, check=True, capture_output=True)
    subprocess.run(
        ["git", "config", "user.email", "t@t"], cwd=repo, check=True, capture_output=True,
    )
    subprocess.run(
        ["git", "config", "user.name", "t"], cwd=repo, check=True, capture_output=True,
    )
    (repo / "tracked.py").write_text("print(0)\n", encoding="utf-8")
    subprocess.run(["git", "add", "tracked.py"], cwd=repo, check=True, capture_output=True)
    subprocess.run(
        ["git", "commit", "-m", "init"], cwd=repo, check=True, capture_output=True,
    )
    # Pre-existing untracked diagnostics (the false-apply case).
    for name in ("cg1.txt", "cg2.txt", "diag_out.txt"):
        (repo / name).write_text(f"noise {name}\n", encoding="utf-8")

    wt_info = add_worktree(str(repo), branch="seed-base-test", base="HEAD")
    wt_path = wt_info["path"]
    try:
        seeded = seed_worktree_from_goal(
            str(repo), wt_path, f"analyze the repository at {repo}",
        )
        assert seeded.paths, "expected dynamic/dir seed of untracked diagnostics"
        n = commit_seed_baseline(wt_path, seeded.paths)
        assert n >= 1
        patch, files = finalize_worktree_patch(wt_path)
        assert patch.strip() == ""
        assert files == []
        # Real worker edit after baseline still shows up.
        (Path(wt_path) / "tracked.py").write_text("print(1)\n", encoding="utf-8")
        patch2, files2 = finalize_worktree_patch(wt_path)
        assert "tracked.py" in files2
        assert "tracked.py" in patch2
        for name in ("cg1.txt", "cg2.txt", "diag_out.txt"):
            assert name not in files2
    finally:
        remove_worktree(str(repo), wt_path, force=True)


def test_finish_preserves_routing_artifact(monkeypatch):
    from harness.config import HarnessConfig
    from harness.conversation import ConversationalSession

    monkeypatch.setattr(
        "harness.local_job_routing.preview_agentic_route",
        lambda goal, role="implement": {
            "model_id": "z-ai/glm-4.9",
            "est_cost_usd": 0.01,
            "artifact": {
                "type": "ROUTING",
                "headline": "Routed to z-ai/glm-4.9",
                "created_by": "router",
                "model": "z-ai/glm-4.9",
                "est_cost_usd": 0.01,
                "role": role,
                "rejected": [],
                "detail": "test",
            },
        },
    )
    cfg = HarnessConfig(driver="stub-oracle-v2", state_dir=tempfile.mkdtemp())
    s = ConversationalSession(cfg)
    s._register_local_job(
        "local-fin-r", "edit", role="implement", engine="agentic", model="",
    )
    s._finish_local_job(
        "local-fin-r", ok=True, summary="done", files=["a.py"],
        tokens=100, engine="agentic", model="z-ai/glm-4.9",
        est_cost_usd=0.05,
    )
    job = s._local_jobs["local-fin-r"]
    types = [a.get("type") for a in job["artifacts"]]
    assert "ROUTING" in types
    assert "patch" in types
    routing = next(a for a in job["artifacts"] if a["type"] == "ROUTING")
    assert abs(routing["est_cost_usd"] - 0.01) < 1e-9
    assert abs(job["est_cost_usd"] - 0.05) < 1e-9
    assert max_single_file_rewrite_lines() >= 50
