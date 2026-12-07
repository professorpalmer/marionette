import math
import os
import tempfile
import pytest
from dataclasses import dataclass
from harness.context_budget import (
    BudgetConfig,
    budget_for_context_window,
    generate_preview,
    spill_to_disk,
    maybe_persist_result,
    enforce_turn_budget,
    PERSISTED_OUTPUT_TAG,
    _MIN_RESULT_SIZE_CHARS,
    _MIN_TURN_BUDGET_CHARS,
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


def test_generate_preview():
    content = "line1\nline2\nline3\nline4\nline5\n"
    preview, has_more = generate_preview(content, max_chars=15)
    assert preview == "line1\nline2\n"
    assert has_more is True

    preview, has_more = generate_preview("hello", max_chars=10)
    assert preview == "hello"
    assert has_more is False


def test_spill_to_disk():
    with tempfile.TemporaryDirectory() as tmpdir:
        content = "full content details go here"
        path = spill_to_disk(content, "res123", tmpdir)
        assert os.path.exists(path)
        assert path.endswith("pmharness-results/res123.txt")
        with open(path, "r", encoding="utf-8") as f:
            assert f.read() == content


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


def test_enforce_turn_budget():
    with tempfile.TemporaryDirectory() as tmpdir:
        # Use realistic larger budget sizes so the replacement messages (approx 250 chars)
        # do not trigger cascade spilling of everything.
        config = BudgetConfig(max_result_chars=200, turn_budget_chars=3000)
        messages = [
            {"role": "tool", "tool_call_id": "tc1", "content": "small content"},  # 13 chars
            {"role": "tool", "tool_call_id": "tc2", "content": "a" * 150},  # 150 chars
            {"role": "tool", "tool_call_id": "tc3", "content": "b" * _GATE_FLOOR_CHARS},
        ]
        # Total: 5163 chars (> 3000 turn_budget_chars)
        # tc3 is the largest and gets persisted first.
        enforce_turn_budget(messages, tmpdir, config)

        assert PERSISTED_OUTPUT_TAG in messages[2]["content"]
        assert "tc3" in messages[2]["content"]
        assert messages[0]["content"] == "small content"  # small was untouched


def test_enforce_turn_budget_under_budget():
    with tempfile.TemporaryDirectory() as tmpdir:
        config = BudgetConfig(max_result_chars=20, turn_budget_chars=100)
        messages = [
            {"role": "tool", "tool_call_id": "tc1", "content": "small"},
            {"role": "tool", "tool_call_id": "tc2", "content": "medium"},
        ]
        original = [dict(m) for m in messages]
        enforce_turn_budget(messages, tmpdir, config)
        assert messages == original


def test_enforce_turn_budget_already_persisted_skipped():
    with tempfile.TemporaryDirectory() as tmpdir:
        config = BudgetConfig(max_result_chars=200, turn_budget_chars=3000)
        # Total size exceeds budget, but msg0 is already persisted.
        messages = [
            {"role": "tool", "tool_call_id": "tc1", "content": f"{PERSISTED_OUTPUT_TAG} already saved"},
            {"role": "tool", "tool_call_id": "tc2", "content": "b" * _GATE_FLOOR_CHARS},
        ]
        enforce_turn_budget(messages, tmpdir, config)
        assert PERSISTED_OUTPUT_TAG in messages[0]["content"]
        assert "already saved" in messages[0]["content"]
        assert PERSISTED_OUTPUT_TAG in messages[1]["content"]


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
    act3 = DummyAction(kind="read_file", path="test.txt", start_line=8)
    ok, status, val = session._do_read_file(act3)
    assert ok is True
    assert status == "success"
    assert val == "[lines 8-10 of 10]\nLine 8\nLine 9\nLine 10"


def test_read_file_large_file_guard(tmp_path):
    conf = DummyConfig(repo=str(tmp_path))
    session = ConversationalSession(conf)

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


def test_budget_for_context_window_invalid_returns_legacy_defaults(clear_budget_env):
    """None / zero / negative keep Marionette historical defaults."""
    for bad in (None, 0, -5):
        cfg = budget_for_context_window(bad)
        assert cfg.max_result_chars == 8000
        assert cfg.turn_budget_chars == 48000
        assert cfg.preview_chars == 1500


def test_budget_for_context_window_large_model_grows_to_ceiling(clear_budget_env):
    """A 200K window spills at 16k chars (2%), not 8k; read_file gets twice that."""
    cfg = budget_for_context_window(200_000)
    assert cfg.max_result_chars == 16_000
    assert cfg.turn_budget_chars == 96_000
    assert cfg.resolve_threshold("read_file") == 32_000
    assert cfg.resolve_threshold("run_command") == 16_000
    big = budget_for_context_window(1_000_000)
    assert (big.max_result_chars, big.turn_budget_chars) == (16_000, 96_000)
    mid = budget_for_context_window(128_000)
    assert mid.max_result_chars == int(128_000 * 4 * 0.02)


def test_budget_for_context_window_env_pins_the_cap(monkeypatch):
    monkeypatch.setenv("HARNESS_MAX_TOOL_RESULT_CHARS", "8000")
    monkeypatch.setenv("HARNESS_TURN_BUDGET_CHARS", "48000")
    cfg = budget_for_context_window(1_000_000)
    assert cfg.max_result_chars == 8000
    assert cfg.turn_budget_chars == 48000
    assert cfg.resolve_threshold("read_file") == 16_000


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


def test_large_read_file_stays_inline_on_a_large_window(tmp_path, clear_budget_env):
    conf = DummyConfig(repo=str(tmp_path), max_context_tokens=200_000)
    session = ConversationalSession(conf)
    session.state_dir = str(tmp_path / "state")
    act = DummyAction(kind="read_file", path="a.py")
    act.tool_call_id = "call_3"
    text = "line of code\n" * 2_000  # 26k chars, about 2,000 lines
    session._append_action_result(act, "call_3", text, True)
    assert session._history[-1]["content"].startswith(text)


def test_budget_for_context_window_small_model_scales_down(clear_budget_env):
    """A small window shrinks under Marionette caps (Hermes 15%/30% fractions).

    window_chars = 8192*4 = 32768; per_result = 15% = 4915; per_turn = 30% = 9830.
    Both below the 8K/48K caps and above the floors.
    """
    cfg = budget_for_context_window(8_192)
    assert cfg.max_result_chars == int(8_192 * 4 * 0.15)
    assert cfg.turn_budget_chars == int(8_192 * 4 * 0.30)
    assert cfg.max_result_chars < 8000
    assert cfg.turn_budget_chars < 48000
    assert cfg.preview_chars == 1500


def test_budget_for_context_window_tiny_model_floored(clear_budget_env):
    """Tiny windows cannot drop below usable floors."""
    cfg = budget_for_context_window(256)
    assert cfg.max_result_chars == _MIN_RESULT_SIZE_CHARS
    assert cfg.turn_budget_chars == _MIN_TURN_BUDGET_CHARS


def test_budget_for_context_window_legacy_budgetconfig_unchanged(clear_budget_env):
    """Plain BudgetConfig() stays byte-compatible with pre-scaling defaults."""
    cfg = BudgetConfig()
    assert cfg.max_result_chars == 8000
    assert cfg.turn_budget_chars == 48000
    assert cfg.preview_chars == 1500
    assert cfg.tool_overrides == {}


def test_session_context_budget_scales_with_max_context_tokens(tmp_path, clear_budget_env):
    """Live ConversationalSession wires budget_for_context_window(max_context_tokens)."""
    conf = DummyConfig(repo=str(tmp_path), max_context_tokens=8_192)
    session = ConversationalSession(conf)
    expected = budget_for_context_window(8_192)
    assert session.context_budget_config.max_result_chars == expected.max_result_chars
    assert session.context_budget_config.turn_budget_chars == expected.turn_budget_chars
    assert session.context_budget_config.max_result_chars == int(8_192 * 4 * 0.15)
    assert session.context_budget_config.turn_budget_chars == int(8_192 * 4 * 0.30)


def test_session_context_budget_large_window_keeps_defaults(tmp_path, clear_budget_env):
    """Default / large windows keep historical Marionette caps on the live session."""
    conf = DummyConfig(repo=str(tmp_path), max_context_tokens=96_000)
    session = ConversationalSession(conf)
    assert session.context_budget_config.max_result_chars == 8000
    assert session.context_budget_config.turn_budget_chars == 48000


def test_explicit_read_file_threshold_can_be_unbounded(clear_budget_env):
    cfg = BudgetConfig(max_result_chars=100, tool_overrides={"read_file": float("inf")})
    assert math.isinf(cfg.resolve_threshold("read_file"))
    assert cfg.resolve_threshold("read_file") == float("inf")
    assert cfg.resolve_threshold("command") == 100
    assert cfg.resolve_threshold("shell") == 100


def test_resolve_threshold_tool_override_wins_for_unpinned(clear_budget_env):
    cfg = BudgetConfig(max_result_chars=8000, tool_overrides={"web_fetch": 500})
    assert cfg.resolve_threshold("web_fetch") == 500
    assert cfg.resolve_threshold("other") == 8000


def test_maybe_persist_honors_explicit_unbounded_override(tmp_path):
    """Callers can prevent persist/read loops without weakening defaults."""
    content = "x" * _GATE_FLOOR_CHARS
    config = BudgetConfig(
        max_result_chars=10,
        turn_budget_chars=50,
        tool_overrides={"read_file": float("inf")},
    )
    res = maybe_persist_result(
        content=content,
        result_id="call_abc",
        state_dir=str(tmp_path),
        config=config,
        tool_name="read_file",
    )
    assert res == content
    assert PERSISTED_OUTPUT_TAG not in res


def test_append_action_result_propagates_tool_name_override(tmp_path, clear_budget_env):
    """_append_action_result passes act.kind so explicit tool_overrides apply."""
    conf = DummyConfig(repo=str(tmp_path), max_context_tokens=96_000)
    session = ConversationalSession(conf)
    session.context_budget_config = BudgetConfig(
        max_result_chars=10,
        turn_budget_chars=48000,
        tool_overrides={"read_file": float("inf")},
    )
    large = "x" * _GATE_FLOOR_CHARS
    pinned = DummyAction(kind="read_file", path="big.txt")
    session._append_action_result(pinned, "aid_pinned", large, is_native=True)
    other = DummyAction(kind="web_fetch", path="unused")
    session._append_action_result(other, "aid_other", large, is_native=True)
    tool_msgs = [m for m in session._history if m.get("role") == "tool"]
    assert len(tool_msgs) == 2
    assert tool_msgs[0]["content"] == large
    assert PERSISTED_OUTPUT_TAG not in tool_msgs[0]["content"]
    assert PERSISTED_OUTPUT_TAG in tool_msgs[1]["content"]


def test_read_file_still_persists_and_saves_without_override(tmp_path, clear_budget_env):
    """read_file is not unbounded by default — large results still spill + save."""
    from harness.tool_output_savings import get_ledger, tokens_avoided

    conf = DummyConfig(repo=str(tmp_path), max_context_tokens=96_000)
    session = ConversationalSession(conf)
    session.harness_session_id = "read-savings"
    session.context_budget_config = BudgetConfig(
        max_result_chars=800,
        turn_budget_chars=48000,
        preview_chars=400,
    )
    large = "x" * _GATE_FLOOR_CHARS
    act = DummyAction(kind="read_file", path="big.txt")
    session._append_action_result(act, "read_file_1", large, is_native=True)
    tool_msgs = [m for m in session._history if m.get("role") == "tool"]
    assert len(tool_msgs) == 1
    compact = tool_msgs[0]["content"]
    assert PERSISTED_OUTPUT_TAG in compact
    assert len(compact) < len(large)
    summary = get_ledger(session.state_dir).summarize(session_id="read-savings")
    assert summary.record_count == 1
    assert summary.tokens_saved == tokens_avoided(len(large), len(compact))


def test_scaled_budget_constrains_oversized_generic_result(tmp_path, clear_budget_env):
    """Scaled small-window budget still persists non-pinned oversized results."""
    cfg = budget_for_context_window(8_192)
    huge = "y" * max(_GATE_FLOOR_CHARS, cfg.max_result_chars + 1)
    assert cfg.resolve_threshold("web_fetch") < len(huge)
    msg = maybe_persist_result(
        content=huge,
        result_id="web_fetch_1",
        state_dir=str(tmp_path),
        config=cfg,
        tool_name="web_fetch",
    )
    assert PERSISTED_OUTPUT_TAG in msg


def test_maybe_persist_result_keeps_media_inline(tmp_path, clear_budget_env):
    from harness.context_budget import can_externalize, looks_like_media

    payload = "data:image/png;base64," + ("A" * _GATE_FLOOR_CHARS)
    assert looks_like_media(payload)
    assert can_externalize(payload) is False
    config = BudgetConfig(max_result_chars=10, turn_budget_chars=50)
    msg = maybe_persist_result(payload, "img1", str(tmp_path), config)
    assert msg == payload
    assert PERSISTED_OUTPUT_TAG not in msg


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


def test_enforce_turn_budget_honors_sensitive_tool_name(tmp_path, monkeypatch, clear_budget_env):
    monkeypatch.setenv("HARNESS_SPILL_SENSITIVE_TOOLS", "run_command")
    large = "z" * _GATE_FLOOR_CHARS
    config = BudgetConfig(max_result_chars=10, turn_budget_chars=100)
    messages = [
        {"role": "tool", "tool_call_id": "sec", "content": large, "tool_name": "run_command"},
        {"role": "tool", "tool_call_id": "ok", "content": "w" * _GATE_FLOOR_CHARS, "tool_name": "read_file"},
    ]
    enforce_turn_budget(messages, str(tmp_path), config)
    assert messages[0]["content"] == large
    assert PERSISTED_OUTPUT_TAG in messages[1]["content"]


def test_maybe_persist_result_requires_read_tool(tmp_path, clear_budget_env):
    large = "r" * _GATE_FLOOR_CHARS
    config = BudgetConfig(max_result_chars=10, turn_budget_chars=50)
    msg = maybe_persist_result(
        large, "noread", str(tmp_path), config, has_read_tool=False,
    )
    assert msg == large


def test_persisted_preview_is_the_text_after_the_preview_line():
    from harness.context_budget import build_persisted_message, persisted_preview

    inner = "x sections\n\nPreview (first 9 chars):\nnot the start"
    for preview, uri in ((inner, None), ("(run_ipython [stdlib] ok)\n41", "spill://s1/out.txt")):
        block = build_persisted_message(preview, False, 90000, "/s/out.txt", spill_uri=uri)
        assert persisted_preview(block) == preview + "\n</persisted-output>"
    assert persisted_preview("a note about <persisted-output>\nPreview (x):\ntext") is None
    assert persisted_preview("<persisted-output>\nno preview line") is None
