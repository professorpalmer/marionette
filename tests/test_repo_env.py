"""HARNESS_REPO publish must not clobber a different live workspace."""

from __future__ import annotations

import os

from harness.repo_env import publish_harness_repo


def test_publish_does_not_clobber_different_live_repo(monkeypatch, tmp_path):
    """Release-gate flake: a late runner build must not undo a session switch."""
    a =tmp_path / "repo_a"
    b = tmp_path / "repo_b"
    a.mkdir()
    b.mkdir()
    monkeypatch.setenv("HARNESS_REPO", str(a))
    publish_harness_repo(str(b), force=False)
    assert os.environ["HARNESS_REPO"] == str(a)
