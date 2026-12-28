import os
import shutil
import subprocess
import tempfile

import pytest

from harness.checkpoints import CheckpointStore


@pytest.fixture
def temp_git_repo():
    temp_dir = tempfile.mkdtemp()
    try:
        subprocess.run(["git", "init"], cwd=temp_dir, check=True, capture_output=True)
        subprocess.run(["git", "config", "user.name", "Test User"], cwd=temp_dir, check=True)
        subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=temp_dir, check=True)
        
        # Create an initial commit so we have a valid HEAD
        file1 = os.path.join(temp_dir, "file1.txt")
        with open(file1, "w") as f:
            f.write("initial content")
        subprocess.run(["git", "add", "file1.txt"], cwd=temp_dir, check=True)
        subprocess.run(["git", "commit", "-m", "initial commit"], cwd=temp_dir, check=True)
        
        yield temp_dir
    finally:
        # ignore_errors: git background maintenance can race the teardown walk
        # (observed on macOS CI: FileNotFoundError on maintenance.lock).
        shutil.rmtree(temp_dir, ignore_errors=True)


def test_checkpoint_lifecycle(temp_git_repo):
    repo = temp_git_repo
    store = CheckpointStore(repo, session_id="sess-lifecycle")
    assert store._enabled is True

    # 1. Take snapshot of base state
    c1 = store.snapshot(label="Base state", trigger="test")
    assert c1 is not None

    # Verify commit exists and list() returns it
    lst = store.list()
    assert len(lst) == 1
    assert lst[0]["id"] == c1
    assert lst[0]["label"] == "Base state"
    assert lst[0]["trigger"] == "test"
    assert lst[0]["session_id"] == "sess-lifecycle"
    assert lst[0].get("repo_hash")

    # Save HEAD before modifications
    head_proc = subprocess.run(["git", "rev-parse", "HEAD"], cwd=repo, check=True, capture_output=True, text=True)
    orig_head = head_proc.stdout.strip()

    # 2. Modify a file, create an untracked file
    file1 = os.path.join(repo, "file1.txt")
    with open(file1, "w") as f:
        f.write("modified content")

    file2 = os.path.join(repo, "file2.txt")
    with open(file2, "w") as f:
        f.write("untracked file content")

    # 3. Restore base checkpoint
    res = store.restore(c1)
    assert res["ok"] is True
    assert "auto_snapshot_id" in res

    # Verify HEAD didn't move
    head_proc_after = subprocess.run(["git", "rev-parse", "HEAD"], cwd=repo, check=True, capture_output=True, text=True)
    assert head_proc_after.stdout.strip() == orig_head

    # Verify file1 was restored to "initial content"
    with open(file1, "r") as f:
        assert f.read() == "initial content"

    # Verify file2 (created after checkpoint) was removed
    assert not os.path.exists(file2)

    # 4. Verify auto-snapshot works: restoring the auto-snapshot should bring back modifications!
    auto_id = res["auto_snapshot_id"]
    res_undo = store.restore(auto_id)
    assert res_undo["ok"] is True

    with open(file1, "r") as f:
        assert f.read() == "modified content"
    with open(file2, "r") as f:
        assert f.read() == "untracked file content"



def test_checkpoint_restore_wrong_session_refused(temp_git_repo):
    repo = temp_git_repo
    store_a = CheckpointStore(repo, session_id="session-a")
    id_a = store_a.snapshot(label="owned by A", trigger="test")
    assert id_a

    store_b = CheckpointStore(repo, session_id="session-b")
    res = store_b.restore(id_a)
    assert res["ok"] is False
    assert "session" in res["error"].lower()

    diff = store_b.diff(id_a)
    assert diff["ok"] is False
    assert "session" in diff["error"].lower()

    # Same-session restore still works
    ok = store_a.restore(id_a)
    assert ok["ok"] is True




def test_snapshot_works_without_a_git_identity(tmp_path, monkeypatch):
    """A fresh container has no user.name/email. commit-tree failed with 128 there."""
    repo = tmp_path / "repo"
    repo.mkdir()
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    # Like a container's root@<id>: git must not guess an identity.
    monkeypatch.setenv("GIT_CONFIG_COUNT", "1")
    monkeypatch.setenv("GIT_CONFIG_KEY_0", "user.useConfigOnly")
    monkeypatch.setenv("GIT_CONFIG_VALUE_0", "true")
    for key in ("GIT_AUTHOR_NAME", "GIT_AUTHOR_EMAIL", "GIT_COMMITTER_NAME", "GIT_COMMITTER_EMAIL", "EMAIL"):
        monkeypatch.delenv(key, raising=False)
    ident = ["-c", "user.name=Seed", "-c", "user.email=seed@example.com"]
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    (repo / "a.txt").write_text("one\n")
    subprocess.run(["git", "add", "a.txt"], cwd=repo, check=True)
    subprocess.run(["git", *ident, "commit", "-q", "-m", "seed"], cwd=repo, check=True)
    probe = subprocess.run(["git", "commit-tree", "HEAD^{tree}", "-m", "x"], cwd=repo, capture_output=True)
    assert probe.returncode != 0  # the setup really has no identity

    (repo / "a.txt").write_text("two\n")
    store = CheckpointStore(str(repo), session_id="sess-noident")
    assert store.snapshot("Before editing a.txt", "edit_file")
