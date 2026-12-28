"""What a worker changed reaches the project as it is: line ends, names, and no build artifacts."""
from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from harness import edit_engines
from harness.config import HarnessConfig
from harness.conversation import ConversationalSession


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True).stdout.decode()


@pytest.fixture
def repo(tmp_path):
    folder = tmp_path / "repo"
    folder.mkdir()
    _git(folder, "init", "-q")
    for key, value in (("user.name", "t"), ("user.email", "t@localhost"), ("core.autocrlf", "false")):
        _git(folder, "config", key, value)
    (folder / "win.txt").write_bytes(b"one\r\ntwo\r\nthree\r\n")
    (folder / "é.txt").write_bytes(b"old\n")
    (folder / "fixture" / "node_modules").mkdir(parents=True)
    (folder / "fixture" / "node_modules" / "kept.js").write_bytes(b"old\n")
    (folder / "hidden" / "node_modules").mkdir(parents=True)
    (folder / "hidden" / "node_modules" / "kept.js").write_bytes(b"old\n")
    (folder / ".gitignore").write_bytes(b"*.log\nhidden/node_modules\n")
    _git(folder, "add", "-A")
    _git(folder, "add", "-f", "hidden/node_modules/kept.js")
    _git(folder, "commit", "-q", "-m", "c")
    return folder


def _worker(repo: Path, files: dict) -> tuple:
    base = _git(repo, "rev-parse", "HEAD").strip()
    with edit_engines.managed_worktree(str(repo)) as path:
        for name, data in files.items():
            Path(path, name).parent.mkdir(parents=True, exist_ok=True)
            Path(path, name).write_bytes(data)
        return edit_engines.finalize_worktree_patch(path, base)


def _apply(repo: Path, tmp_path: Path, patch: str) -> tuple:
    session = ConversationalSession(HarnessConfig(driver="stub-oracle-v2", state_dir=str(tmp_path / "state"), repo=str(repo)))
    return session._apply_worker_patch([{"type": "patch", "payload": {"unified_diff": patch}}])


@pytest.mark.parametrize("cut", ["\n"])
def test_a_change_in_a_file_with_windows_line_ends_goes_in(repo, tmp_path, cut):
    patch, files = _worker(repo, {"win.txt": b"one\r\nTWO\r\nthree\r\n"})
    applied, _files, message = _apply(repo, tmp_path, patch[:-1] if cut else patch)
    assert applied, message
    assert files == ["win.txt"]
    assert (repo / "win.txt").read_bytes() == b"one\r\nTWO\r\nthree\r\n"



def test_no_build_artifact_is_part_of_the_change(repo):
    patch, files = _worker(repo, {
        "node_modules/a/b.js": b"x\n", "pkg/node_modules/a/b.js": b"x\n", "pkg/__pycache__/m.txt": b"x\n",
        "x.egg-info/PKG": b"x\n", "pkg/x.egg-info/PKG": b"x\n", "pkg/.mypy_cache/3/c.json": b"{}\n", "pkg/m.pyc": b"x\n",
        "pkg/real.py": b"x = 1\n", "fixture/node_modules/kept.js": b"new\n", "fixture/node_modules/new.js": b"x\n",
        "hidden/node_modules/kept.js": b"new\n", "hidden/node_modules/junk.js": b"x\n",
    })
    # The project keeps both kept.js files in git, and git shows new.js as a new file.
    assert files == ["fixture/node_modules/kept.js", "fixture/node_modules/new.js", "hidden/node_modules/kept.js", "pkg/real.py"]



def test_a_new_empty_file_does_not_claim_the_place_of_another(repo, tmp_path):
    patch, _files = _worker(repo, {"pkg/__init__.py": b"", "pkg/a.py": b"a = 1\n"})
    (repo / "pkg").mkdir()
    (repo / "pkg" / "__init__.py").write_bytes(b"mine\n")
    applied, _files, message = _apply(repo, tmp_path, patch)
    assert not applied and "pkg/__init__.py already exists" in message
    assert (repo / "pkg" / "__init__.py").read_bytes() == b"mine\n" and not (repo / "pkg" / "a.py").exists()
    (repo / "pkg" / "__init__.py").write_bytes(b"")
    applied, _files, message = _apply(repo, tmp_path, patch)
    assert applied, message
    assert (repo / "pkg" / "a.py").read_bytes() == b"a = 1\n"
