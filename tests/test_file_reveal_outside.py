from __future__ import annotations

import os
from types import SimpleNamespace
from unittest import mock

from harness.api.files import FileServices, post_file_reveal


def _svc(repo):
    return FileServices(cfg=SimpleNamespace(repo=str(repo)), sessions=None, upload_dir="")


def test_reveal_shows_an_outside_file_that_the_editor_previews(tmp_path, monkeypatch):
    # Regression: the editor opens ~/Downloads/x.md read-only, and its
    # "Show in Finder" got 403 because reveal used the workspace write rule.
    home = tmp_path / "home"
    (home / "Downloads").mkdir(parents=True)
    outside = home / "Downloads" / "sigel.md"
    outside.write_text("# notes\n")
    repo = home / "ws"
    repo.mkdir()
    monkeypatch.setenv("HOME", str(home))
    with mock.patch("harness.file_reveal.reveal_in_file_manager", return_value=None) as reveal:
        status, body = post_file_reveal({"path": str(outside)}, _svc(repo))
    assert status == 200, body
    assert reveal.call_args[0][0] == os.path.realpath(str(outside))


def test_reveal_still_refuses_a_hidden_folder_outside_the_workspace(tmp_path, monkeypatch):
    home = tmp_path / "home"
    (home / ".ssh").mkdir(parents=True)
    key = home / ".ssh" / "id_test"
    key.write_text("secret\n")
    repo = home / "ws"
    repo.mkdir()
    monkeypatch.setenv("HOME", str(home))
    with mock.patch("harness.file_reveal.reveal_in_file_manager", return_value=None) as reveal:
        status, _ = post_file_reveal({"path": str(key)}, _svc(repo))
    assert status == 403
    assert not reveal.called
