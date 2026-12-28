import os
import shutil
import tempfile
import subprocess

from harness.worker import ProviderWorker, is_obviously_destructive
from harness.conversation import ConversationalSession, ConvEvent


def create_temp_git_repo():
    # Unique parent so xdist workers do not share /tmp/.pmharness-worktrees.
    root = tempfile.mkdtemp()
    repo_dir = os.path.join(root, "repo")
    os.mkdir(repo_dir)
    subprocess.run(["git", "init", "-b", "main"], cwd=repo_dir, capture_output=True)
    subprocess.run(["git", "config", "user.name", "Test User"], cwd=repo_dir, capture_output=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=repo_dir, capture_output=True)
    
    with open(os.path.join(repo_dir, "test.txt"), "w") as f:
        f.write("hello\n")
    subprocess.run(["git", "add", "test.txt"], cwd=repo_dir, capture_output=True)
    subprocess.run(["git", "commit", "-m", "initial commit"], cwd=repo_dir, capture_output=True)
    return repo_dir


def test_is_obviously_destructive():
    # Destructive patterns
    assert is_obviously_destructive("rm -rf /") is True
    assert is_obviously_destructive("rm -rf ~") is True
    assert is_obviously_destructive(":(){:|:&};:") is True
    assert is_obviously_destructive("mkfs.ext4 /dev/sdb1") is True
    assert is_obviously_destructive("dd if=/dev/zero of=/dev/sd") is True
    assert is_obviously_destructive("git push origin --force") is True
    assert is_obviously_destructive("git push --force") is True
    assert is_obviously_destructive("RM -RF /") is True  # Case insensitive
    assert is_obviously_destructive("  rm   -rf   ~  ") is True  # Whitespace robust
    
    # Safe patterns
    assert is_obviously_destructive("pytest -q") is False
    assert is_obviously_destructive("git diff") is False
    assert is_obviously_destructive("rm -rf temp_folder_name") is False
    assert is_obviously_destructive("echo hello") is False

    # Catastrophic roots stay blocked, including flag-order/verbosity variants
    # and bare top-level system directories.
    assert is_obviously_destructive("rm -fr /") is True
    assert is_obviously_destructive("rm -rfv /") is True
    assert is_obviously_destructive("rm -rf /*") is True
    assert is_obviously_destructive("rm -rf /etc") is True
    assert is_obviously_destructive("rm -rf /home") is True
    assert is_obviously_destructive("rm -rf /Users") is True
    assert is_obviously_destructive("rm -rf ~/*") is True
    assert is_obviously_destructive("rm -rf $HOME") is True

    # Legitimate absolute project/temp cleanups must NOT be flagged -- this is
    # the over-broad `rm -rf /` regex fix (previously any absolute path matched).
    assert is_obviously_destructive("rm -rf /home/user/project/build") is False
    assert is_obviously_destructive("rm -rf /Users/someone/marionette/dist") is False
    assert is_obviously_destructive("rm -rf /var/folders/tmp/xyz") is False
    assert is_obviously_destructive("rm -rf ~/project/node_modules") is False

    # --force-with-lease is the SAFE variant and must not be denied, even though
    # its substring is `--force`. (The plain force-push above stays blocked.)
    assert is_obviously_destructive("git push --force-with-lease origin main") is False
    assert is_obviously_destructive("git push --force-with-lease") is False


def test_patch_subprocess_run_nested_guard_stays_armed():
    """Concurrent workers share one reference-counted guard: an inner/earlier
    holder exiting must not disarm the destructive-command guard while an outer
    holder is still active (the run_parallel race)."""
    from harness.worker import patch_subprocess_run

    real_run = subprocess.run
    with patch_subprocess_run("/tmp"):
        assert subprocess.run is not real_run  # guard armed
        with patch_subprocess_run("/tmp"):
            assert subprocess.run is not real_run
        # Inner holder exited; guard MUST remain armed for the outer holder.
        assert subprocess.run is not real_run, "guard disarmed while an outer worker is still active"
        blocked = subprocess.run("rm -rf /", shell=True)
        assert blocked.returncode == 1
        assert "rejected by safety guardrails" in (blocked.stdout or "")
    # Last holder exited -> fully restored.
    assert subprocess.run is real_run



def test_worker_success(monkeypatch):
    repo_dir = create_temp_git_repo()
    try:
        # We monkeypatch ConversationalSession.run_auto to simulate writing a file and yielding some events.
        def mock_run_auto(self, objective, budget=None, require_codegraph=True, **kwargs):
            # self is the ConversationalSession instance
            assert self.config.repo != repo_dir  # Must be a separate worktree path
            assert os.path.exists(self.config.repo)
            
            # Write a real file in the worktree
            filepath = os.path.join(self.config.repo, "added_by_worker.txt")
            with open(filepath, "w") as f:
                f.write("this is a new file created by the worker\n")
                
            yield ConvEvent("message", {"text": "I have created the added_by_worker.txt file."})
            yield ConvEvent("auto_halt", {"reason": "pilot reports objective met"})

        monkeypatch.setattr(ConversationalSession, "run_auto", mock_run_auto)

        # Let's run the worker
        worker = ProviderWorker(
            repo=repo_dir,
            goal="Create a file added_by_worker.txt with custom text",
            run_tests="echo 'tests passed'",
            keep_worktree_on_failure=True
        )
        
        # Verify the setup
        assert worker.repo == os.path.abspath(repo_dir)
        assert worker.goal == "Create a file added_by_worker.txt with custom text"
        
        res = worker.run()
        
        # Verify result
        assert res.ok is True
        assert res.patch != ""
        assert "added_by_worker.txt" in res.files_changed
        assert "added_by_worker.txt" in res.patch
        assert "this is a new file created by the worker" in res.patch
        assert "tests passed" in res.test_output
        assert "pilot reports objective met" in res.summary
        assert "I have created the added_by_worker.txt file." in res.summary
        
        # Verify worktree is cleaned up on success
        assert not os.path.exists(res.worktree)
        
        # Verify the patch applies cleanly to the original repo
        patch_file = os.path.join(repo_dir, "change.patch")
        with open(patch_file, "w") as f:
            f.write(res.patch)
            
        p_apply = subprocess.run(
            ["git", "apply", "change.patch"],
            cwd=repo_dir,
            capture_output=True,
            text=True
        )
        assert p_apply.returncode == 0
        
        # Verify original repo now has the file
        created_file_path = os.path.join(repo_dir, "added_by_worker.txt")
        assert os.path.exists(created_file_path)
        with open(created_file_path, "r") as f:
            assert f.read() == "this is a new file created by the worker\n"
            
    finally:
        shutil.rmtree(repo_dir)



def test_worker_leaf_mode_schemas():
    from harness.pilot import build_tools_schema

    # 1. build_tools_schema with no_delegation=True
    schema_worker = build_tools_schema(no_delegation=True)
    tool_names_worker = {t["function"]["name"] for t in schema_worker}

    # Excludes delegation actions
    assert "run_implement" not in tool_names_worker
    assert "run_parallel" not in tool_names_worker
    assert "run_swarm" not in tool_names_worker

    # Includes direct-edit actions
    assert "write_file" in tool_names_worker
    assert "read_file" in tool_names_worker
    assert "run_command" in tool_names_worker
    assert "list_dir" in tool_names_worker
    assert "search_codegraph" not in tool_names_worker
    assert "query_wiki" not in tool_names_worker

    # 2. build_tools_schema by default (regression guard)
    schema_default = build_tools_schema()
    tool_names_default = {t["function"]["name"] for t in schema_default}
    assert "run_implement" in tool_names_default
    assert "run_parallel" in tool_names_default
    assert "run_swarm" in tool_names_default
    assert "search_codegraph" in tool_names_default
    assert "query_wiki" in tool_names_default
