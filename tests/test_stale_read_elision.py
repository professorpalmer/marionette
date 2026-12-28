"""Superseded whole-file reads are elided from the outgoing prompt.

Token minimization: when the model reads the same file more than once, the older
full copies keep costing input tokens every turn. The pre-send pass replaces
every earlier read of a path with a one-line pointer and keeps only the latest,
without mutating stored history. Ranged reads and single reads are untouched, and
the internal _read_path tag never leaks to the provider.

Hermetic: exercises _elide_stale_reads directly.
"""
import tempfile

from harness.config import HarnessConfig
from harness.conversation import ConversationalSession


def _s():
    return ConversationalSession(HarnessConfig(state_dir=tempfile.mkdtemp()))


def _hist():
    return [
        {"role": "tool", "tool_call_id": "1", "content": "FOO V1" * 100, "_read_path": "foo.py"},
        {"role": "assistant", "content": "ok"},
        {"role": "tool", "tool_call_id": "2", "content": "BAR" * 100, "_read_path": "bar.py"},
        {"role": "tool", "tool_call_id": "3", "content": "FOO V2 LATEST" * 100, "_read_path": "foo.py"},
    ]



def test_pairing_keys_preserved_and_tag_stripped():
    out = _s()._elide_stale_reads(_hist())
    for m in out:
        assert "_read_path" not in m, "internal tag must not reach the provider"
    # tool_call_id preserved so tool-result pairing stays valid
    assert out[0]["tool_call_id"] == "1"
    assert out[3]["tool_call_id"] == "3"



def _read(path, start=None, limit=None):
    from harness.pilot import PilotAction
    return PilotAction(kind="read_file", path=path, start_line=start, limit=limit)



def test_repeated_identical_slice_is_elided_other_slices_kept(tmp_path):
    cfg = HarnessConfig(driver="stub-oracle-v2", state_dir=str(tmp_path / "s"), repo=str(tmp_path))
    s = ConversationalSession(cfg)
    msgs = [
        {"role": "tool", "tool_call_id": "a", "content": "slice one v1", "_read_path": s._read_elision_key(_read("harness/x.py", 1, 150))},
        {"role": "tool", "tool_call_id": "b", "content": "slice two", "_read_path": s._read_elision_key(_read("harness/x.py", 151, 150))},
        {"role": "tool", "tool_call_id": "c", "content": "slice one v2", "_read_path": s._read_elision_key(_read(str(tmp_path / "harness/x.py"), 1, 150))},
    ]
    out = s._elide_stale_reads(msgs)
    assert out[0]["content"].startswith("[earlier read of harness/x.py:1+150")
    assert out[1]["content"] == "slice two"
    assert out[2]["content"] == "slice one v2"



def test_append_only_keeps_earlier_reads_on_the_wire():
    # Eliding an earlier read rewrites the prompt deep in history: the prefix cache is lost from there on, and a local
    # host with recurrent layers (Bonsai/Mirai) reads the whole conversation again. Under append-only nothing is elided.
    s = _s()
    s._append_only = True
    hist = _hist()
    out = s._wire_history(hist)
    assert out == hist
    assert "FOO V1" in out[0]["content"]
