from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock

from harness.edit_diff import edit_diff, read_text_for_diff
from harness.pilot import PilotAction
from harness.send_loop_phases import dispatch_local_action



def test_a_crlf_file_diffs_as_lf_lines(tmp_path):
    path = tmp_path / "calc.py"
    path.write_bytes(b"def add(a, b):\r\n    return a - b\r\n")
    before = read_text_for_diff(str(path))
    path.write_bytes(b"def add(a, b):\r\n    return a + b\r\n")
    diff = edit_diff(before, str(path), "calc.py")
    assert (diff["added"], diff["removed"]) == (1, 1)
    assert "\r" not in diff["patch"]
    assert "+    return a + b\n" in diff["patch"]



def test_edit_file_action_result_carries_the_diff(tmp_path):
    target = tmp_path / "b.py"
    target.write_text("x = 1\n", encoding="utf-8")

    def do_edit(act, write=True):
        if write:
            target.write_text("x = 2\n", encoding="utf-8")
        return True, "ok", "1 replacement"

    session = SimpleNamespace(
        config=SimpleNamespace(repo=str(tmp_path)),
        harness_session_id="sess",
        _checkpoints=SimpleNamespace(snapshot=MagicMock(return_value=None)),
        _do_edit_file=do_edit,
        _append_action_result=MagicMock(),
    )
    act = PilotAction(kind="edit_file", path="b.py", old_str="1", new_str="2")
    events = list(dispatch_local_action(session, act, "e1", True, []))
    diff = events[0].data["diff"]
    assert (diff["added"], diff["removed"]) == (1, 1)
    assert "+x = 2\n" in diff["patch"]


def test_counts_and_patch_for_an_edit(tmp_path):
    path = tmp_path / "calc.py"
    path.write_text("def add(a, b):\n    return a - b\n", encoding="utf-8")
    before = read_text_for_diff(str(path))
    path.write_text("def add(a, b):\n    return a + b\n", encoding="utf-8")
    diff = edit_diff(before, str(path), "src/calc.py")
    assert diff["added"] == 1 and diff["removed"] == 1
    assert "-    return a - b\n" in diff["patch"] and "+    return a + b\n" in diff["patch"]
    assert diff["patch"].startswith("--- a/src/calc.py\n+++ b/src/calc.py\n")
    assert diff["truncated"] is False
