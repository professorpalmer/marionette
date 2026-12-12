"""ripgrep exit 2 with matches is a partial search, not a failed one.

One unreadable folder or broken link made ripgrep exit 2, and search_files
dropped every match it had found. The matches now stay, and a note names
what ripgrep could not read. Exit 2 with no match still fails, so a missing
target never reads as an empty search.
"""

from __future__ import annotations

import os
import shutil
import sys

import pytest

from harness.config import HarnessConfig
from harness.conversation import ConversationalSession
from harness.pilot import PilotAction

pytestmark = [
    pytest.mark.skipif(shutil.which("rg") is None, reason="ripgrep not installed"),
    pytest.mark.skipif(sys.platform == "win32" or os.geteuid() == 0,
                       reason="needs a folder that this user cannot read"),
]


@pytest.fixture
def ws(tmp_path):
    repo = tmp_path / "repo"
    (repo / "open").mkdir(parents=True)
    (repo / "open" / "a.txt").write_text("needle here\n", encoding="utf-8")
    locked = repo / "locked"
    locked.mkdir()
    (locked / "b.txt").write_text("needle hidden\n", encoding="utf-8")
    locked.chmod(0)
    session = ConversationalSession(HarnessConfig(repo=str(repo), swarm_adapter="demo",
                                                  state_dir=str(tmp_path / "state")))
    try:
        yield session
    finally:
        locked.chmod(0o755)


def _search(session, query):
    return session._do_search_files(PilotAction(kind="search_files", query=query, arguments={}))


def test_matches_stay_when_a_folder_is_unreadable(ws):
    ok, status, text = _search(ws, "needle")
    assert ok, (status, text)
    assert "open/a.txt:1:needle here" in text
    assert "Search incomplete" in text and "locked" in text


def test_no_match_and_an_unreadable_folder_still_fails(ws):
    ok, _status, text = _search(ws, "absent-word")
    assert not ok
    assert "ripgrep failed with code 2" in text
