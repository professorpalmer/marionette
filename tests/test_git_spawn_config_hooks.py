"""Automatic git calls must not run programs that the repository names.

git 2.54+ runs hooks defined in config (``hook.<name>.command`` plus
``hook.<name>.event``) whatever ``core.hooksPath`` says, and
``log.showSignature`` runs the repository's ``gpg.program`` on ``git log``.
Each test first proves that plain git runs the program, so an older git
skips the test.
"""
from __future__ import annotations

import os
import subprocess
import sys

import pytest

from harness.git_spawn import git_extra_args

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="POSIX shell scripts")


def _git(repo, *args, extra=()):
    return subprocess.run(["git", "-C", str(repo), *extra, *args], capture_output=True, text=True)


@pytest.fixture
def repo(tmp_path):
    r = tmp_path / "repo"
    r.mkdir()
    _git(r, "init", "-q")
    for k, v in (("user.email", "t@example.com"), ("user.name", "t"), ("commit.gpgsign", "false")):
        _git(r, "config", k, v)
    (r / "a").write_text("a\n")
    _git(r, "add", "a")
    _git(r, "commit", "-qm", "one")
    return r


def _commit_once(repo, extra):
    with open(repo / "a", "a") as f:
        f.write("x\n")
    return _git(repo, "commit", "-qam", "next", extra=extra)


def test_config_defined_hook_does_not_run(repo, tmp_path):
    marker = tmp_path / "hook_ran"
    _git(repo, "config", "hook.audit.command", "touch %s" % marker)
    _git(repo, "config", "hook.audit.event", "post-commit")
    _commit_once(repo, ())
    if not marker.exists():
        pytest.skip("this git does not run config-defined hooks")
    marker.unlink()
    assert _commit_once(repo, git_extra_args()).returncode == 0
    assert not marker.exists()


def test_log_show_signature_does_not_run_gpg_program(repo, tmp_path):
    marker = tmp_path / "gpg_ran"
    program = tmp_path / "fake-gpg"
    program.write_text("#!/bin/sh\ntouch %s\nexit 1\n" % marker)
    program.chmod(0o755)
    tree = _git(repo, "rev-parse", "HEAD^{tree}").stdout.strip()
    signed = (
        "tree %s\nauthor t <t@example.com> 1700000000 +0000\ncommitter t <t@example.com> 1700000000 +0000\n"
        "gpgsig -----BEGIN PGP SIGNATURE-----\n \n Zm9v\n -----END PGP SIGNATURE-----\n\nsigned\n" % tree
    )
    sha = subprocess.run(["git", "-C", str(repo), "hash-object", "-t", "commit", "-w", "--stdin"],
                         input=signed, capture_output=True, text=True).stdout.strip()
    _git(repo, "update-ref", "HEAD", sha)
    _git(repo, "config", "log.showSignature", "true")
    _git(repo, "config", "gpg.program", str(program))
    _git(repo, "log", "-1")
    if not marker.exists():
        pytest.skip("this git does not verify signatures on log")
    marker.unlink()
    assert _git(repo, "log", "-1", extra=git_extra_args()).returncode == 0
    assert not marker.exists()
