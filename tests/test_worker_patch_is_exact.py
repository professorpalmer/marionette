"""What a worker changed reaches the project as it is: line ends, names, and no build artifacts."""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

from harness import edit_engines, nested_sessions, worktree_seed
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


@pytest.mark.parametrize("cut", ["", "\n"])
def test_a_change_in_a_file_with_windows_line_ends_goes_in(repo, tmp_path, cut):
    patch, files = _worker(repo, {"win.txt": b"one\r\nTWO\r\nthree\r\n"})
    applied, _files, message = _apply(repo, tmp_path, patch[:-1] if cut else patch)
    assert applied, message
    assert files == ["win.txt"]
    assert (repo / "win.txt").read_bytes() == b"one\r\nTWO\r\nthree\r\n"


def test_names_are_the_real_names(repo, tmp_path):
    patch, files = _worker(repo, {"é.txt": b"new\n"})
    assert files == ["é.txt"]
    assert _apply(repo, tmp_path, patch)[0]
    assert (repo / "é.txt").read_bytes() == b"new\n"


def test_no_build_artifact_is_part_of_the_change(repo):
    patch, files = _worker(repo, {
        "node_modules/a/b.js": b"x\n", "pkg/node_modules/a/b.js": b"x\n", "pkg/__pycache__/m.txt": b"x\n",
        "x.egg-info/PKG": b"x\n", "pkg/x.egg-info/PKG": b"x\n", "pkg/.mypy_cache/3/c.json": b"{}\n", "pkg/m.pyc": b"x\n",
        "pkg/real.py": b"x = 1\n", "fixture/node_modules/kept.js": b"new\n", "fixture/node_modules/new.js": b"x\n",
        "hidden/node_modules/kept.js": b"new\n", "hidden/node_modules/junk.js": b"x\n",
    })
    # The project keeps both kept.js files in git, and git shows new.js as a new file.
    assert files == ["fixture/node_modules/kept.js", "fixture/node_modules/new.js", "hidden/node_modules/kept.js", "pkg/real.py"]


@pytest.mark.skipif(sys.platform == "win32", reason="Windows has no such names")
def test_seeded_files_keep_odd_names(repo):
    names = ["end ", " start", "a\rb.log", "a\\b.txt"]
    for name in names:
        (repo / name).write_bytes(b"x\n")
    assert worktree_seed.commit_seed_baseline(str(repo), names) == 3  # The .log is ignored.
    assert _git(repo, "status", "--porcelain") == ""


@pytest.mark.skipif(sys.platform == "win32", reason="Windows has no such names")
def test_a_project_folder_that_ends_in_a_space(repo, tmp_path):
    odd = tmp_path / "app "
    repo.rename(odd)
    assert nested_sessions._git_out(str(odd), "rev-parse", "--show-toplevel")[1].endswith("app ")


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


@pytest.mark.skipif(sys.platform == "win32", reason="A link needs special rights there")
def test_a_seeded_file_in_a_linked_folder(repo, tmp_path):
    (repo / "real").mkdir()
    (repo / "real" / "a.txt").write_bytes(b"x\n")
    (repo / "link").symlink_to("real")
    (repo / "out").symlink_to(tmp_path)
    (tmp_path / "secret.txt").write_bytes(b"x\n")
    (repo / "b.txt").write_bytes(b"x\n")
    assert worktree_seed.commit_seed_baseline(str(repo), ["link/a.txt", "out/secret.txt", "b.txt", "link", "out"]) == 4
    assert _git(repo, "status", "--porcelain") == ""


def test_an_empty_file_is_known_without_its_id():
    from harness.diffreview import new_empty_files

    head = "diff --git a/{0} b/{0}\nnew file mode 100644\nindex 0000..{1}\n"
    diff = (head.format("a", "e69d") + head.format("b", "587b") + "--- /dev/null\n+++ b/b\n@@ -0,0 +1 @@\n+x\n"
            + head.format("c", "f76d") + "Binary files /dev/null and b/c differ\n")
    assert new_empty_files(diff) == ["a"]
