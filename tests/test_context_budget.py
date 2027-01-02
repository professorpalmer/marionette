import os
import re
import tempfile
import pytest
from dataclasses import dataclass
from harness.context_budget import (
    BudgetConfig,
    maybe_persist_result,
    PERSISTED_OUTPUT_TAG,
)
from harness.conversation import ConversationalSession
from harness.tool_dispatch import _slice_bounds, _slice_header

# Content above the shared offload floor (aligned with max_result_chars).
# 2000 tokens ~= 8000 chars; keep a margin so spill stubs clearly pass the gate.
_GATE_FLOOR_CHARS = 12_500


@dataclass
class DummyConfig:
    repo: str = ""
    driver: str = "stub-oracle-v2"
    reach: str = "local"
    state_dir: str = ""
    swarm_adapter: str = ""
    max_context_tokens: int = 96000


@dataclass
class DummyAction:
    kind: str
    path: str
    start_line: int = None
    limit: int = None


@pytest.fixture
def clear_budget_env(monkeypatch):
    """Hardcoded default assertions must not see ambient budget env overrides."""
    monkeypatch.delenv("HARNESS_MAX_TOOL_RESULT_CHARS", raising=False)
    monkeypatch.delenv("HARNESS_TURN_BUDGET_CHARS", raising=False)



def test_maybe_persist_result():
    with tempfile.TemporaryDirectory() as tmpdir:
        config = BudgetConfig(max_result_chars=10, turn_budget_chars=50)

        # Small content
        small = "small"
        res = maybe_persist_result(small, "id1", tmpdir, config)
        assert res == small

        # Large content (above offload gate floor)
        large = "x" * _GATE_FLOOR_CHARS
        res = maybe_persist_result(large, "id2", tmpdir, config)
        assert PERSISTED_OUTPUT_TAG in res
        assert "pmharness-results/id2.txt" in res
        assert "Use read_file with start_line and limit to read specific sections" in res

        # File contents should match
        file_path = os.path.join(tmpdir, "pmharness-results", "id2.txt")
        with open(file_path, "r", encoding="utf-8") as f:
            assert f.read() == large


def test_maybe_persist_result_exception_fallback():
    config = BudgetConfig(max_result_chars=10, turn_budget_chars=50)
    content = "x" * _GATE_FLOOR_CHARS
    # Embedded NUL makes the path unwritable on every platform (Windows happily
    # creates "/nonexistent_directory_cannot_write/!" at the drive root).
    res = maybe_persist_result(content, "id123", "/nonexistent\0directory", config)
    assert "[Truncated: tool response was" in res
    assert "Full output could not be saved" in res



def test_read_file_offset_limit(tmp_path):
    # Create dummy session
    conf = DummyConfig(repo=str(tmp_path))
    session = ConversationalSession(conf)

    # Create dummy file with 10 lines
    file_content = "\n".join(f"Line {i}" for i in range(1, 11))
    fpath = tmp_path / "test.txt"
    fpath.write_text(file_content, encoding="utf-8")

    # Read small file, no offset/limit
    act1 = DummyAction(kind="read_file", path="test.txt")
    ok, status, val = session._do_read_file(act1)
    assert ok is True
    assert status == "success"
    assert val == file_content

    s_idx, e_idx = _slice_bounds(3, 4, 10)
    assert (s_idx, e_idx) == (2, 6)
    assert _slice_header(s_idx + 1, e_idx, 10) == "[lines 3-6 of 10; next start_line=7]\n"
    assert _slice_bounds(8, None, 10) == (7, 10)
    assert _slice_bounds(None, 2, 10) == (0, 2)

    # Read with start_line and limit
    act2 = DummyAction(kind="read_file", path="test.txt", start_line=3, limit=4)
    ok, status, val = session._do_read_file(act2)
    assert ok is True
    assert status == "success"
    # Lines 3, 4, 5, 6 -- the header names the next offset because more remains.
    expected = "[lines 3-6 of 10; next start_line=7]\nLine 3\nLine 4\nLine 5\nLine 6\n"
    assert val == expected

    # Read with start_line only (no limit)
    act3 = DummyAction(kind="read_file", path="test.txt", start_line=8, limit=[1])
    ok, status, val = session._do_read_file(act3)
    assert ok is True
    assert status == "success"
    assert val == "[lines 8-10 of 10]\nLine 8\nLine 9\nLine 10"


@pytest.mark.parametrize("window", [8_000, 200_000, 1_000_000])
def test_a_long_read_keeps_its_full_amount_and_goes_on(tmp_path, window):
    """A read over the limit gave 1,500 characters, and a document took many steps."""
    session = ConversationalSession(DummyConfig(repo=str(tmp_path), max_context_tokens=window))
    session.harness_session_id = "long-read"
    text = "".join(f"{i:05d} " + "x" * (i % 90) + "\n" for i in range(1, 1900))
    (tmp_path / "long.md").write_text(text, encoding="utf-8")
    limit = session.context_budget_config.resolve_threshold("read_file")

    got, start, steps = "", 1, 0
    while start:
        act = DummyAction(kind="read_file", path="long.md", start_line=start)
        ok, _status, val = session._do_read_file(act)
        session._append_action_result(act, f"a{start}", f"(read_file long.md returned)\n{val}", False, ok=ok)
        seen = session._history[-1]["content"]
        assert PERSISTED_OUTPUT_TAG not in seen
        steps += 1
        more = re.search(r"next start_line=(\d+)", seen)
        lines = re.findall(r"^\d{5} x*$", seen, re.MULTILINE)
        got += "".join(line + "\n" for line in lines)
        start = int(more.group(1)) if more else 0
    assert got == text
    assert steps <= len(text) // (max(limit, 8_000) - 1_200) + 1


def test_read_file_large_file_guard(tmp_path):
    conf = DummyConfig(repo=str(tmp_path))
    session = ConversationalSession(conf)
    session.context_budget_config = BudgetConfig(tool_overrides={"read_file": float("inf")})

    # Create large file: 2100 lines (exceeds 2000 lines guard)
    large_lines = [f"This is line {i}" for i in range(1, 2101)]
    file_content = "\n".join(large_lines)
    fpath = tmp_path / "large.txt"
    fpath.write_text(file_content, encoding="utf-8")

    # Read large file, no range specified -> guard triggers
    act = DummyAction(kind="read_file", path="large.txt")
    ok, status, val = session._do_read_file(act)
    assert ok is True
    assert status == "success"
    assert "[file is large (2100 lines); re-read with start_line and limit to see specific sections]" in val
    # Hermes-competitive default window: first ~2000 lines, not a 100-line head.
    assert "This is line 1\n" in val
    assert "This is line 2000\n" in val
    assert "This is line 2001\n" not in val
    assert "truncated after line 2000" in val
    assert "continue with start_line=2001" in val

    # Read large file WITH range specified -> guard does NOT trigger
    act_ranged = DummyAction(kind="read_file", path="large.txt", start_line=105, limit=5)
    ok, status, val = session._do_read_file(act_ranged)
    assert ok is True
    assert status == "success"
    assert "This is line 105" in val
    assert "[lines 105-109 of 2100; next start_line=110]" in val


def test_regression_simulated_bug(tmp_path, clear_budget_env):
    conf = DummyConfig(repo=str(tmp_path))
    session = ConversationalSession(conf)

    assert session.context_budget_config.turn_budget_chars == 48000

    large_block = "x" * 33000
    for i in range(6):
        act = DummyAction(kind="read_file", path=f"file_{i}.txt")
        session._append_action_result(act, f"aid_{i}", large_block, is_native=True)

    tool_msgs = [m for m in session._history if m.get("role") == "tool"]
    assert len(tool_msgs) == 6

    from harness.context_budget import enforce_turn_budget
    enforce_turn_budget(
        tool_messages=tool_msgs,
        state_dir=session._state_dir_or_tempdir,
        config=session.context_budget_config,
    )

    total_chars = sum(len(m["content"]) for m in tool_msgs)
    assert total_chars <= session.context_budget_config.turn_budget_chars


# ---------------------------------------------------------------------------
# budget_for_context_window + explicit tool overrides
# ---------------------------------------------------------------------------



def test_spill_read_is_cut_inline_without_a_new_spill(tmp_path, clear_budget_env):
    conf = DummyConfig(repo=str(tmp_path), max_context_tokens=200_000)
    session = ConversationalSession(conf)
    session.state_dir = str(tmp_path / "state")
    results = tmp_path / "state" / "pmharness-results"
    results.mkdir(parents=True)
    spilled = results / "call_1.txt"
    spilled.write_text("x" * 50_000, encoding="utf-8")

    act = DummyAction(kind="read_file", path=str(spilled))
    act.tool_call_id = "call_2"
    session._append_action_result(act, "call_2", "y\n" * 25_000, True)
    content = session._history[-1]["content"]
    assert PERSISTED_OUTPUT_TAG not in content
    assert str(spilled) in content
    assert len(content) < 33_000
    assert sorted(p.name for p in results.iterdir()) == ["call_1.txt"]

    uri_act = DummyAction(kind="read_file", path="spill://sess/call_1")
    assert session._is_spill_read(uri_act)
    assert not session._is_spill_read(DummyAction(kind="read_file", path="src/x.py"))



def test_maybe_persist_result_respects_sensitive_tools(tmp_path, monkeypatch, clear_budget_env):
    monkeypatch.setenv("HARNESS_SPILL_SENSITIVE_TOOLS", "run_command,secret_scan")
    large = "s" * _GATE_FLOOR_CHARS
    config = BudgetConfig(max_result_chars=10, turn_budget_chars=50)
    kept = maybe_persist_result(
        large, "sec1", str(tmp_path), config, tool_name="run_command",
    )
    spilled = maybe_persist_result(
        large, "ok1", str(tmp_path), config, tool_name="read_file",
    )
    assert kept == large
    assert PERSISTED_OUTPUT_TAG in spilled
