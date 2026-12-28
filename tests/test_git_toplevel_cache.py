"""Bounded TTL cache for harness.paths.git_toplevel."""
from __future__ import annotations

import subprocess
import time
from unittest import mock

import pytest

from harness import paths


def _git_init(repo: str) -> None:
    subprocess.run(
        ["git", "init"],
        cwd=repo,
        check=True,
        capture_output=True,
        text=True,
    )


@pytest.fixture(autouse=True)
def _clear_git_toplevel_cache():
    with paths._git_toplevel_lock:
        paths._git_toplevel_cache.clear()
    yield
    with paths._git_toplevel_lock:
        paths._git_toplevel_cache.clear()



def test_git_toplevel_cache_expires_ttl(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    _git_init(str(root))

    first = paths.git_toplevel(str(root))
    assert first is not None

    with mock.patch.object(paths.subprocess, "run", wraps=paths.subprocess.run) as wrapped:
        assert paths.git_toplevel(str(root)) is not None
        assert wrapped.call_count == 0
        # Deterministically expire every entry (no wall-clock sleeps: CI timing
        # around a tiny TTL flaked). Expiry must force a fresh subprocess probe.
        with paths._git_toplevel_lock:
            expired = time.monotonic() - 1.0
            for key, (value, _exp) in list(paths._git_toplevel_cache.items()):
                paths._git_toplevel_cache[key] = (value, expired)
        assert paths.git_toplevel(str(root)) is not None
        assert wrapped.call_count >= 1
