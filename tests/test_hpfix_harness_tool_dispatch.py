from __future__ import annotations

import pytest
from harness import task_container as tc
from harness.paths import tool_target_path
from harness.tool_dispatch import _file_tool_write_denial


@pytest.fixture
def container(tmp_path, monkeypatch):
    monkeypatch.setenv(tc.RELAY_ENV, "http://relay.invalid")
    monkeypatch.setenv(tc.MIRROR_ENV, str(tmp_path / "m"))
    monkeypatch.setenv(tc.ROOTS_ENV, "/app:/data")
    tc.reset_for_tests()
    yield tc.mirror()
    tc.reset_for_tests()


def _denial(path, repo):
    return _file_tool_write_denial(path, repo, tool_target_path(path, repo))


def test_git_dir_in_task_root_stays_protected(container):
    text = _denial("/app/.git/config", container.local_workdir)
    assert text is not None
    assert "Protected path" in text
