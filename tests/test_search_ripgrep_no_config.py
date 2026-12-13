"""search_files must not read a ripgrep config file of the user.

ripgrep reads the file named in RIPGREP_CONFIG_PATH. A glob or a max-count
there hid matches from search_files and changed the line format that the
parser reads. The tool now passes --no-config. Idea from the Pi grep tool.
"""
from __future__ import annotations

import shutil

import pytest

from harness.config import HarnessConfig
from harness.conversation import ConversationalSession
from harness.pilot import PilotAction

pytestmark = pytest.mark.skipif(shutil.which("rg") is None, reason="ripgrep not installed")


@pytest.fixture
def session(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "a.py").write_text("needle one\nneedle two\n", encoding="utf-8")
    rc = tmp_path / "ripgreprc"
    rc.write_text("--glob=!*.py\n--max-count=1\n--column\n", encoding="utf-8")
    monkeypatch.setenv("RIPGREP_CONFIG_PATH", str(rc))
    return ConversationalSession(HarnessConfig(repo=str(repo), swarm_adapter="demo",
                                               state_dir=str(tmp_path / "state")))


def test_a_user_ripgrep_config_does_not_change_the_search(session):
    ok, status, text = session._do_search_files(
        PilotAction(kind="search_files", query="needle", arguments={}))
    assert ok, text
    assert "a.py:1:needle one" in text
    assert "a.py:2:needle two" in text


def test_the_probe_count_ignores_the_user_config(session):
    assert session._ripgrep_probe_count(shutil.which("rg"), "NEEDLE", ["."], "case_insensitive") == 2
