"""Dest git spawn neutralization (env + -c flags)."""
from __future__ import annotations

import pytest


from harness.git_spawn import git_extra_args, git_spawn_env



def test_git_spawn_env_never_raises_on_unusable_base():
    class _Boom:
        def keys(self):
            raise RuntimeError("nope")

        def __iter__(self):
            raise RuntimeError("nope")

    env = git_spawn_env(_Boom())  # type: ignore[arg-type]
    assert env == {}



def test_a_bare_repository_in_the_tree_is_not_found_by_a_walk_up(tmp_path):
    # Idea from OpenClaw 45775e0675c (MIT): a cloned tree can hold a bare
    # repository, and its config must not apply to a git call in that folder.
    import subprocess

    ws = tmp_path / "ws"
    ws.mkdir()
    subprocess.run(["git", "init", "-q", str(ws)], check=True)
    planted = ws / "planted.git"
    subprocess.run(["git", "init", "-q", "--bare", str(planted)], check=True)

    def run(cwd):
        return subprocess.run(["git", *git_extra_args(), "rev-parse", "--show-toplevel"],
                              cwd=str(cwd), capture_output=True, text=True)

    inside = run(planted)
    assert inside.returncode != 0 and "safe.bareRepository" in inside.stderr
    from pathlib import Path

    assert Path(run(ws).stdout.strip()).resolve() == ws.resolve()



@pytest.mark.parametrize("setting", ["diff.noprefix", "diff.mnemonicPrefix"])
def test_a_worker_patch_applies_with_each_prefix_setting(tmp_path, monkeypatch, setting):
    import subprocess

    from harness.git_spawn import GIT_DIFF_CONTENT_ARGS

    config = tmp_path / "gitconfig"
    config.write_text("[diff]\n\t%s = true\n[user]\n\tname = T\n\temail = t@example.com\n"
                      % setting.split(".")[1], encoding="utf-8")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(config))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    repo = tmp_path / "repo"
    (repo / "src").mkdir(parents=True)

    def git(*args, **kwargs):
        return subprocess.run(["git", "-C", str(repo), *git_extra_args(), *args],
                              check=True, capture_output=True, **kwargs).stdout

    git("init", "-q")
    (repo / "src" / "a.py").write_bytes(b"old\n")
    git("add", "src/a.py")
    git("commit", "-qm", "first")
    (repo / "src" / "a.py").write_bytes(b"new\n")
    git("add", "src/a.py")
    patch_text = git("diff", "--cached", *GIT_DIFF_CONTENT_ARGS, "--no-color", "HEAD", "--")
    assert b"--- a/src/a.py" in patch_text
    git("reset", "-q", "--hard")
    git("apply", input=patch_text)
    assert (repo / "src" / "a.py").read_bytes() == b"new\n"
