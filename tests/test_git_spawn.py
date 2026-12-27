"""Dest git spawn neutralization (env + -c flags)."""
from __future__ import annotations

import pytest

from tests._isolation import isolated_patch
from unittest.mock import MagicMock, patch

from harness.git_spawn import git_extra_args, git_spawn_env
from harness.workspaces import _git


def test_git_spawn_env_copies_base_and_keeps_inherited_gitconfig():
    env = git_spawn_env(
        {
            "PATH": "/bin",
            "GIT_CONFIG_NOSYSTEM": "0",
            "GIT_CONFIG_GLOBAL": "/tmp/user.gitconfig",
        }
    )
    assert env["PATH"] == "/bin"
    assert env["GIT_CONFIG_NOSYSTEM"] == "0"
    assert env["GIT_CONFIG_GLOBAL"] == "/tmp/user.gitconfig"


def test_git_spawn_env_does_not_wipe_system_or_global_gitconfig():
    env = git_spawn_env({"PATH": "/bin"})
    assert "GIT_CONFIG_NOSYSTEM" not in env
    assert "GIT_CONFIG_GLOBAL" not in env


def test_git_spawn_env_never_raises_on_unusable_base():
    class _Boom:
        def keys(self):
            raise RuntimeError("nope")

        def __iter__(self):
            raise RuntimeError("nope")

    env = git_spawn_env(_Boom())  # type: ignore[arg-type]
    assert env == {}


def test_git_extra_args_disable_hooks_fsmonitor_and_help_alias():
    args = git_extra_args()
    paired = list(zip(args[0::2], args[1::2]))
    assert all(flag == "-c" for flag, _ in paired)
    assert ("-c", "core.hooksPath=") in paired
    assert ("-c", "core.fsmonitor=") in paired
    assert ("-c", "core.fsmonitorHook=") in paired
    assert ("-c", "alias.help=help") in paired


def test_workspaces_git_passes_hooks_path_neutralize():
    mock_proc = MagicMock(returncode=0, stdout="", stderr="")
    with isolated_patch("harness.workspaces", "subprocess", "run", return_value=mock_proc) as mocked:
        _git("/tmp/repo", "status", "--porcelain")
    argv = list(mocked.call_args.args[0])
    assert argv[:3] == ["git", "-C", "/tmp/repo"]
    pairs = list(zip(argv, argv[1:]))
    assert ("-c", "core.hooksPath=") in pairs
    assert argv[-2:] == ["status", "--porcelain"]
    env = mocked.call_args.kwargs.get("env") or {}
    assert env.get("GIT_CONFIG_NOSYSTEM") != "1"
    assert env.get("GIT_CONFIG_GLOBAL") not in {"/dev/null", "NUL", "nul"}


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


def test_the_electron_git_bridge_uses_the_same_git_flags():
    # The source-control pane commits through webapp/electron/git-bridge.cjs.
    # Its flag list missed the config-defined hook guard once.
    import json
    import shutil
    import subprocess
    from pathlib import Path

    import pytest

    node = shutil.which("node")
    if not node:
        pytest.skip("node is not installed")
    bridge = Path(__file__).resolve().parents[1] / "webapp" / "electron" / "git-bridge.cjs"
    script = "process.stdout.write(JSON.stringify(require(%s).GIT_EXTRA_ARGS))" % json.dumps(str(bridge))
    out = subprocess.run([node, "-e", script], capture_output=True, text=True, check=True).stdout
    assert json.loads(out) == list(git_extra_args())


def test_the_electron_git_bridge_uses_the_same_diff_flags():
    from pathlib import Path

    from harness.git_spawn import GIT_DIFF_CONTENT_ARGS

    bridge = Path(__file__).resolve().parents[1] / "webapp" / "electron" / "git-bridge.cjs"
    line = next(row for row in bridge.read_text(encoding="utf-8").splitlines()
                if row.startswith("const GIT_DIFF_CONTENT_ARGS"))
    assert [part for part in line.split('"') if part.startswith("--")] == list(GIT_DIFF_CONTENT_ARGS)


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
