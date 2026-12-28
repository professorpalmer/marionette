"""Tests for tool_use/tool_result pairing sanitizer (prevents Anthropic 400 on a
dangling tool_use after an interrupted spree) and the configurable/unlimited
pilot step ceiling.

Wave 2 also covers provider call-site coverage (sanitize immediately before
dispatch), cancel-mid-tool-spree healing, and crash/resume stub-vs-real races.

Wave 4: steer-mid-tool-spree must heal dangling pairs at the same tool-batch
boundary as cancel (safe-boundary cancel/steer).
"""
import copy
import json
import re
import tempfile

from harness.config import HarnessConfig
from harness.conversation import (
    ConversationalSession,
    _is_stub_tool_result,
    canonicalize_outbound_tool_call_ids,
)

_PORTABLE_ID = re.compile(r"^[A-Za-z0-9_-]+$")


def _session():
    cfg = HarnessConfig(driver="stub-oracle-v2", state_dir=tempfile.mkdtemp())
    return ConversationalSession(cfg)


def _assert_all_tool_calls_answered(history):
    answered = {m.get("tool_call_id") for m in history if m.get("role") == "tool"}
    called = set()
    for m in history:
        for tc in (m.get("tool_calls") or []):
            if tc.get("id"):
                called.add(tc["id"])
    assert called <= answered, f"dangling tool_use ids: {called - answered}"
    # Uniqueness: one result per id
    tool_ids = [m.get("tool_call_id") for m in history if m.get("role") == "tool"]
    assert len(tool_ids) == len(set(tool_ids)), f"duplicate tool_result ids: {tool_ids}"



def test_sanitize_drops_duplicate_tool_results():
    # Anthropic 400s "each tool_use must have a single result" when one id is
    # answered twice (stub inserted on interrupt + real result appended on
    # resume). Only one result per id may survive.
    s = _session()
    s._history = [
        {"role": "assistant", "content": "acting", "tool_calls": [
            {"id": "toolu_A", "type": "function", "function": {"name": "run_command", "arguments": "{}"}},
        ]},
        {"role": "tool", "tool_call_id": "toolu_A", "content": "first"},
        {"role": "tool", "tool_call_id": "toolu_A", "content": "second (duplicate)"},
    ]
    s._sanitize_tool_pairs()
    results = [m for m in s._history if m.get("role") == "tool" and m.get("tool_call_id") == "toolu_A"]
    assert len(results) == 1
    assert results[0]["content"] == "first"


def test_sanitize_prefers_real_result_over_stub_duplicate():
    s = _session()
    s._history = [
        {"role": "assistant", "content": "acting", "tool_calls": [
            {"id": "toolu_A", "type": "function", "function": {"name": "run_command", "arguments": "{}"}},
        ]},
        {"role": "tool", "tool_call_id": "toolu_A",
         "content": "(no result: the previous action was interrupted before it completed)"},
        {"role": "tool", "tool_call_id": "toolu_A", "content": "real output"},
    ]
    s._sanitize_tool_pairs()
    results = [m for m in s._history if m.get("role") == "tool" and m.get("tool_call_id") == "toolu_A"]
    assert len(results) == 1
    assert results[0]["content"] == "real output"



def test_sanitize_recasts_leading_orphan_tool_message_as_user():
    # A tool message with no preceding assistant tool_use at all (history was
    # truncated/compacted mid-run) is invalid in any position; it is recast as
    # user content so the output survives without tripping the API.
    s = _session()
    s._history = [
        {"role": "tool", "tool_call_id": "toolu_LOST", "content": "stranded output"},
        {"role": "user", "content": "continue"},
    ]
    s._sanitize_tool_pairs()
    assert all(m.get("role") != "tool" for m in s._history)
    assert any(m.get("role") == "user" and "stranded output" in str(m.get("content"))
               for m in s._history)



def test_steer_format_hardwraps_long_unbroken_token():
    long_token = "a" * 500
    out = ConversationalSession._format_steer_user_content(long_token)
    # The wrapped token lines are the lines made up solely of the run char.
    token_lines = [ln for ln in out.splitlines() if ln and set(ln) == {"a"}]
    assert token_lines, "the token must survive the wrap"
    # Each token line must be clamped to the wrap width (200).
    assert all(len(ln) <= 200 for ln in token_lines), "each token line must be clamped to width"
    # All 500 characters are preserved across the wrap.
    assert sum(len(ln) for ln in token_lines) == 500
    # The 500-char unbroken run was actually broken into multiple lines.
    assert len(token_lines) >= 3
    # Legacy marker helper still wraps for old-history compatibility.
    legacy = ConversationalSession._steer_marker(long_token)
    assert "[OUT-OF-BAND USER MESSAGE" in legacy
    assert sum(1 for ln in legacy.splitlines() if ln and set(ln) == {"a"}) >= 3



class _Resp:
    def __init__(self, text, meta=None):
        self.text = text
        self.error = None
        self.meta = meta or {}
        self.tokens_out = 5
        self.tokens_in = 5


class _CancelMidSpreePilot:
    """Issues a multi-tool spree; Stop arrives before any call starts."""
    supports_streaming = False

    def __init__(self, session):
        self.session = session
        self.calls = 0
        self.histories = []

    def chat(self, hist, tools=None, system=""):
        self.calls += 1
        self.histories.append([dict(m) for m in hist])
        if self.calls == 1:
            # Stop is checked before each action, so none of the three runs.
            self.session._cancel.set()
            return _Resp("", {"tool_calls": [
                {"id": "toolu_A", "type": "function",
                 "function": {"name": "list_dir", "arguments": json.dumps({"path": "."})}},
                {"id": "toolu_B", "type": "function",
                 "function": {"name": "list_dir", "arguments": json.dumps({"path": "."})}},
                {"id": "toolu_C", "type": "function",
                 "function": {"name": "list_dir", "arguments": json.dumps({"path": "."})}},
            ]})
        return _Resp('{"say":"done","actions":[]}')


def test_cancel_mid_tool_spree_heals_dangling_pairs(tmp_path):
    cfg = HarnessConfig(repo=str(tmp_path), state_dir=str(tmp_path / "st"))
    s = ConversationalSession(cfg)
    pilot = _CancelMidSpreePilot(s)
    s.pilot = pilot

    kinds = []
    for ev in s.send("run several tools"):
        kinds.append(ev.kind)

    assert "interrupted" in kinds
    _assert_all_tool_calls_answered(s._history)
    # Abandoned siblings must have interruption stubs, not missing results.
    by_id = {
        m.get("tool_call_id"): m
        for m in s._history
        if m.get("role") == "tool"
    }
    assert "toolu_B" in by_id and "toolu_C" in by_id
    assert "interrupted" in by_id["toolu_B"]["content"]
    assert "interrupted" in by_id["toolu_C"]["content"]
    for tcid in ("toolu_A", "toolu_B", "toolu_C"):
        assert "not started" in by_id[tcid]["content"]
        assert "safe to call it again" in by_id[tcid]["content"]
        assert s._tool_call_start_state(tcid) is False


class _SteerMidSpreePilot:
    """Issues a multi-tool spree; steer arrives after the first tool result."""
    supports_streaming = False

    def __init__(self, session):
        self.session = session
        self.calls = 0
        self.saw_steer = False

    def chat(self, hist, tools=None, system=""):
        self.calls += 1
        for m in hist:
            content = str(m.get("content", ""))
            if m.get("role") == "user" and (
                "change direction" in content or "OUT-OF-BAND" in content
            ):
                self.saw_steer = True
        if self.saw_steer:
            return _Resp('{"say":"Steered.","actions":[]}')
        if self.calls == 1:
            # Enqueue steer so the action loop injects it after toolu_A and
            # abandons toolu_B / toolu_C at the tool-batch boundary.
            self.session.enqueue_steer("change direction")
            return _Resp("", {"tool_calls": [
                {"id": "toolu_A", "type": "function",
                 "function": {"name": "list_dir", "arguments": json.dumps({"path": "."})}},
                {"id": "toolu_B", "type": "function",
                 "function": {"name": "list_dir", "arguments": json.dumps({"path": "."})}},
                {"id": "toolu_C", "type": "function",
                 "function": {"name": "list_dir", "arguments": json.dumps({"path": "."})}},
            ]})
        return _Resp('{"say":"done","actions":[]}')


def test_steer_mid_tool_spree_heals_dangling_pairs(tmp_path):
    """Wave 4: steer abandon must not leave unanswered tool_calls."""
    cfg = HarnessConfig(repo=str(tmp_path), state_dir=str(tmp_path / "st"))
    s = ConversationalSession(cfg)
    pilot = _SteerMidSpreePilot(s)
    s.pilot = pilot

    kinds = []
    for ev in s.send("run several tools"):
        kinds.append(ev.kind)

    assert "steer" in kinds
    assert pilot.saw_steer
    _assert_all_tool_calls_answered(s._history)
    by_id = {
        m.get("tool_call_id"): m
        for m in s._history
        if m.get("role") == "tool"
    }
    assert "toolu_B" in by_id and "toolu_C" in by_id
    assert "interrupted" in by_id["toolu_B"]["content"]
    assert "interrupted" in by_id["toolu_C"]["content"]
    assert not _is_stub_tool_result(by_id["toolu_A"])
    for tcid in ("toolu_B", "toolu_C"):
        assert "not started" in by_id[tcid]["content"]
        assert "superseded by a user steer" in by_id[tcid]["content"]
    # First-class steer is a user-role message after the healed tool pair.
    assert any(
        m.get("role") == "user" and "change direction" in str(m.get("content") or "")
        for m in s._history
    )
    assert not any(
        "OUT-OF-BAND" in str(m.get("content") or "") for m in s._history
    )



def _colon_dup_history():
    """Two reused run_command:0 pairs plus a colon id and an unrelated user turn."""
    return [
        {"role": "system", "content": "sys"},
        {"role": "user", "content": "do it"},
        {"role": "assistant", "content": "step1", "tool_calls": [
            {"id": "run_command:0", "type": "function",
             "function": {"name": "run_command", "arguments": "{}"}},
        ]},
        {"role": "tool", "tool_call_id": "run_command:0", "content": "ok1"},
        {"role": "user", "content": "again"},
        {"role": "assistant", "content": "step2", "tool_calls": [
            {"id": "run_command:0", "type": "function",
             "function": {"name": "run_command", "arguments": "{}"}},
            {"id": "run_command:92", "type": "function",
             "function": {"name": "run_command", "arguments": "{}"}},
        ]},
        {"role": "tool", "tool_call_id": "run_command:0", "content": "ok2"},
        {"role": "tool", "tool_call_id": "run_command:92", "content": "ok92"},
        {"role": "user", "content": "unrelated"},
    ]


def _assistant_tool_ids(messages):
    ids = []
    for m in messages:
        for tc in (m.get("tool_calls") or []):
            if tc.get("id"):
                ids.append(tc["id"])
    return ids


def _assert_adjacent_pairs_match(messages):
    i = 0
    n = len(messages)
    while i < n:
        m = messages[i]
        if m.get("role") == "assistant" and m.get("tool_calls"):
            expected = [tc.get("id") for tc in m["tool_calls"] if tc.get("id")]
            seen = []
            j = i + 1
            while j < n and messages[j].get("role") == "tool":
                tcid = messages[j].get("tool_call_id")
                if tcid:
                    seen.append(tcid)
                j += 1
            assert seen == expected, (expected, seen)
            i = j
            continue
        i += 1



def test_messages_for_provider_canonicalizes_tool_call_ids_without_mutating_history():
    s = _session()
    s._history = _colon_dup_history()
    snapshot = copy.deepcopy(s._history)

    outbound = s._messages_for_provider()
    assert s._history == snapshot

    out_ids = _assistant_tool_ids(outbound)
    assert len(out_ids) == 3
    assert len(set(out_ids)) == 3
    assert all(_PORTABLE_ID.match(i) for i in out_ids)
    assert "run_command:0" not in out_ids
    assert "run_command:92" not in out_ids
    _assert_adjacent_pairs_match(outbound)
    assert any(m.get("role") == "user" and m.get("content") == "unrelated" for m in outbound)

    again = s._messages_for_provider()
    assert _assistant_tool_ids(again) == out_ids
    assert s._history == snapshot



def test_canonicalize_synthesizes_empty_and_missing_tool_call_ids():
    src = [
        {"role": "user", "content": "x"},
        {"role": "assistant", "content": "", "tool_calls": [
            {"type": "function",
             "function": {"name": "run_command", "arguments": "{}"}},
            {"id": "", "type": "function",
             "function": {"name": "read_file", "arguments": "{}"}},
            {"id": "keep_me", "type": "function",
             "function": {"name": "list_dir", "arguments": "{}"}},
        ]},
        {"role": "tool", "content": "a"},
        {"role": "tool", "tool_call_id": "", "content": "b"},
        {"role": "tool", "tool_call_id": "keep_me", "content": "c"},
    ]
    snapshot = copy.deepcopy(src)
    outbound = canonicalize_outbound_tool_call_ids(src)
    assert src == snapshot

    ids = [tc["id"] for tc in outbound[1]["tool_calls"]]
    assert len(ids) == 3
    assert len(set(ids)) == 3
    assert all(_PORTABLE_ID.match(i) for i in ids)
    assert ids[2] == "keep_me"
    assert outbound[2]["tool_call_id"] == ids[0]
    assert outbound[3]["tool_call_id"] == ids[1]
    assert outbound[4]["tool_call_id"] == "keep_me"

    again = canonicalize_outbound_tool_call_ids(src)
    assert [tc["id"] for tc in again[1]["tool_calls"]] == ids
    assert src == snapshot


def test_canonicalize_keeps_gemini_thought_signature_id_verbatim():
    # LiteLLM carries a Gemini thought signature (base64) inside the id.
    # Vertex refuses the next turn if "+", "/" or "=" change (probed on
    # gemini-4-neon: "Invalid thought signature").
    sig_id = "call_3377710187197127701__thought__AY89a+cPOnz/s5V/K18sXZ=="
    src = [
        {"role": "user", "content": "x"},
        {"role": "assistant", "content": "", "tool_calls": [
            {"id": sig_id, "type": "function",
             "function": {"name": "write_file", "arguments": "{}"}},
            {"id": "run_command:0", "type": "function",
             "function": {"name": "run_command", "arguments": "{}"}},
        ]},
        {"role": "tool", "tool_call_id": sig_id, "content": "a"},
        {"role": "tool", "tool_call_id": "run_command:0", "content": "b"},
    ]
    outbound = canonicalize_outbound_tool_call_ids(src)
    assert outbound[1]["tool_calls"][0]["id"] == sig_id
    assert outbound[2]["tool_call_id"] == sig_id
    assert _PORTABLE_ID.match(outbound[1]["tool_calls"][1]["id"])
    _assert_adjacent_pairs_match(outbound)
