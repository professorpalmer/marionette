"""Hermetic Wave 3: visible-schema tool-name repair + invalid-only halt."""
from __future__ import annotations

import copy
import json
import re

import pytest

from harness.config import HarnessConfig
from harness.conversation import ConversationalSession
from harness.pilot import (
    INVALID_ACTION_KIND,
    INVALID_ONLY_HALT_AFTER,
    InvalidAction,
    PilotAction,
    is_invalid_action,
    is_invalid_only_step,
    next_invalid_only_streak,
    parse_tool_calls,
    repair_tool_name,
    tool_names_from_schema,
)
from harness.pilot_tool_recovery import parse_native_tool_turn

_PORTABLE_ID = re.compile(r"^[A-Za-z0-9_-]+$")


SWARM_VISIBLE = ["read_file", "run_command", "run_swarm"]
SWARM_HIDDEN = ["read_file", "run_command"]


def _tc(name, args=None, tc_id="tc1"):
    return {
        "id": tc_id,
        "type": "function",
        "function": {
            "name": name,
            "arguments": json.dumps(args if args is not None else {}),
        },
    }


def _visible_names_in_error(text: str) -> list[str]:
    if "Closest visible:" in text:
        tail = text.split("Closest visible:", 1)[1]
        return [part.strip(" .") for part in tail.split(",") if part.strip()]
    if "e.g. " in text:
        tail = text.split("e.g. ", 1)[1].rstrip(").")
        return [part.strip() for part in tail.split(",") if part.strip()]
    return []


# --- A / B: repair_tool_name + parse_tool_calls ---------------------------

@pytest.mark.parametrize(
    "raw_name",
    ["RunSwarm", "run-swarm", "functions.run_swarm", "run_swrm", "PuppeteerMaster"],
)
def test_a_visible_run_swarm_repairs_common_aliases(raw_name):
    assert repair_tool_name(raw_name, SWARM_VISIBLE) == "run_swarm"
    payload = {"goal": "map auth", "roles": ["explore"]}
    raw = _tc(raw_name, payload, tc_id="call_swarm")
    actions = parse_tool_calls([raw], allowed_names=SWARM_VISIBLE)
    assert len(actions) == 1
    act = actions[0]
    assert act.kind == "run_swarm"
    assert act.goal == "map auth"
    assert act.roles == ["explore"]
    assert act.tool_call_id == "call_swarm"
    assert raw["function"]["name"] == raw_name
    assert getattr(act, "provider_name", "") == raw_name



# --- C: ambiguous / low-score stay invalid, suggestions bounded -----------

def test_c_ambiguous_and_low_score_stay_invalid_and_bound_suggestions():
    assert repair_tool_name("foo_ba", ["foo_baz", "foo_bat"]) is None
    assert repair_tool_name("zzz", SWARM_HIDDEN) is None
    actions = parse_tool_calls(
        [_tc("xyzzy_nope", {"q": 1}, tc_id="tc_unk")],
        allowed_names=SWARM_HIDDEN,
    )
    assert len(actions) == 1
    assert is_invalid_action(actions[0])
    err = actions[0].content or ""
    assert "is not a visible tool" in err
    suggested = _visible_names_in_error(err)
    assert suggested
    assert len(suggested) <= 3
    assert set(suggested) <= set(SWARM_HIDDEN)
    assert "run_swarm" not in err
    assert "Available tools:" not in err
    assert "run_implement" not in err


# --- D: empty names are missing-name InvalidAction, not skipped -----------


# --- E: mixed batch keeps valid actions beside invalid carriers -----------

def test_e_mixed_batch_returns_valid_and_invalid():
    calls = [
        _tc("read_file", {"path": "src/a.py"}, tc_id="tc_ok"),
        _tc("", {"path": "x.py"}, tc_id="tc_blank"),
        _tc("not_a_real_tool", {"goal": "x"}, tc_id="tc_bad"),
    ]
    actions = parse_tool_calls(calls, allowed_names=SWARM_VISIBLE)
    assert len(actions) == 3
    assert actions[0].kind == "read_file"
    assert actions[0].path == "src/a.py"
    assert actions[0].tool_call_id == "tc_ok"
    assert is_invalid_action(actions[1])
    assert "missing" in (actions[1].content or "").lower()
    assert is_invalid_action(actions[2])
    assert "is not a visible tool" in (actions[2].content or "")


# --- helpers: schema extract, MCP, streak, inline -------------------------


def test_g_invalid_only_streak_helper():
    bad = InvalidAction(kind=INVALID_ACTION_KIND, content="nope")
    good = PilotAction(kind="read_file", path="a.py")
    assert is_invalid_only_step([bad, bad]) is True
    assert is_invalid_only_step([bad, good]) is False
    assert is_invalid_only_step([]) is False
    assert next_invalid_only_streak(0, [bad]) == 1
    assert next_invalid_only_streak(1, [bad]) == 2
    assert next_invalid_only_streak(2, [bad]) == INVALID_ONLY_HALT_AFTER
    assert next_invalid_only_streak(2, [good]) == 0
    assert next_invalid_only_streak(2, [bad, good]) == 0
    assert next_invalid_only_streak(2, []) == 0


def test_parse_native_tool_turn_allowlist_and_inline_fallback():
    schema = [
        {"type": "function", "function": {"name": name}}
        for name in SWARM_VISIBLE
    ]
    hidden = parse_native_tool_turn(
        "",
        [_tc("run_swrm", {"goal": "map auth"}, tc_id="tc_typo")],
        "thinking",
        schema,
    )
    turn, calls, content = hidden
    assert turn.actions[0].kind == "run_swarm"
    assert turn.thinking == "thinking"
    assert calls[0]["function"]["name"] == "run_swrm"
    assert content == ""

    blocked = parse_native_tool_turn(
        "",
        [_tc("PuppeteerMaster", {"goal": "x"}, tc_id="tc_hidden")],
        "",
        [{"type": "function", "function": {"name": "read_file"}}],
    )
    assert is_invalid_action(blocked[0].actions[0])
    assert "run_swarm" not in (blocked[0].actions[0].content or "")

    inline = (
        "intro "
        "<function=RunSwarm>\n<parameter=goal>\nmap auth\n</parameter>\n"
        "</function>"
    )
    recovered, synth, stripped = parse_native_tool_turn(inline, [], "r", schema)
    assert recovered.actions[0].kind == "run_swarm"
    assert synth and synth[0]["function"]["name"] == "run_swarm"
    assert "function=" not in stripped


# --- F / G: live send loop ------------------------------------------------

class _ScriptedNativePilot:
    name = "scripted-native-pilot"

    def __init__(self, replies):
        self.replies = list(replies)
        self.seen_tool_names = []
        self.calls = 0

    def complete(self, task_prompt, *, system=None):
        from pmharness.drivers.openai_compat import DriverResponse
        return DriverResponse(text="")

    def chat(self, messages, *, tools=None, system=None, **kwargs):
        from pmharness.drivers.openai_compat import DriverResponse
        self.calls += 1
        self.seen_tool_names.append(tool_names_from_schema(tools))
        if self.replies:
            reply = self.replies.pop(0)
        else:
            reply = {"text": "Done."}
        meta = {
            "tool_calls": reply.get("tool_calls") or [],
            "reasoning": "",
            "finish_reason": "tool_calls" if reply.get("tool_calls") else "stop",
        }
        return DriverResponse(
            text=reply.get("text") or "",
            tokens_out=5,
            latency_ms=1.0,
            meta=meta,
        )


def _session(tmp_path, replies, visible=None, monkeypatch=None):
    if monkeypatch is not None:
        monkeypatch.setenv("HARNESS_MAX_PILOT_STEPS", "8")
    cfg = HarnessConfig(
        driver="stub-oracle-v2",
        state_dir=str(tmp_path / "state"),
        repo=str(tmp_path / "repo"),
    )
    (tmp_path / "repo").mkdir(exist_ok=True)
    (tmp_path / "state").mkdir(exist_ok=True)
    session = ConversationalSession(cfg)
    session.config.no_delegation = True
    session.pilot = _ScriptedNativePilot(replies)
    if visible is not None:
        schema = [
            {"type": "function", "function": {"name": name, "parameters": {
                "type": "object", "properties": {},
            }}}
            for name in visible
        ]
        session._build_visible_tools_schema = lambda: list(schema)
    return session



def test_g_three_invalid_only_steps_halt_after_results(tmp_path, monkeypatch):
    session = _session(
        tmp_path,
        [
            {"tool_calls": [_tc("frobnicate_xyz", {}, tc_id="tc_a")]},
            {"tool_calls": [_tc("frobnicate_xyz", {}, tc_id="tc_b")]},
            {"tool_calls": [_tc("frobnicate_xyz", {}, tc_id="tc_c")]},
            {"text": "should not be reached"},
        ],
        visible=SWARM_HIDDEN,
        monkeypatch=monkeypatch,
    )
    events = list(session.send("degenerate"))
    kinds = [e.kind for e in events]
    assert kinds.count("auto_halt") == 1
    assert "error" in kinds
    halt = next(e for e in events if e.kind == "auto_halt")
    assert "invalid tool" in (halt.data.get("reason") or "").lower()
    done = next(e for e in events if e.kind == "assistant_done")
    assert done.data.get("invalid_tool_halt") is True
    assert done.data.get("stop_cause") == "invalid_tool"
    tool_msgs = [m for m in session._history if m.get("role") == "tool"]
    assert len(tool_msgs) == 3
    assert {m.get("tool_call_id") for m in tool_msgs} == {"tc_a", "tc_b", "tc_c"}
    assert session.pilot.calls == 3
    assert "should not be reached" not in " ".join(
        e.data.get("text") or "" for e in events if e.kind == "message"
    )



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


def test_parse_native_tool_turn_fills_empty_ids_without_mutating_provider():
    schema = [
        {"type": "function", "function": {"name": "read_file"}},
    ]
    keep = _tc("read_file", {"path": "k.txt"}, tc_id="keep_me")
    empty = _tc("read_file", {"path": "e.txt"}, tc_id="")
    missing = {
        "type": "function",
        "function": {
            "name": "read_file",
            "arguments": json.dumps({"path": "m.txt"}),
        },
    }
    raw = [keep, empty, missing]
    snapshot = copy.deepcopy(raw)

    turn, calls, _ = parse_native_tool_turn("", raw, "", schema)
    assert raw == snapshot
    assert calls is not raw
    assert calls[0]["id"] == "keep_me"
    assert calls[1]["id"] and calls[1]["id"] != calls[2]["id"]
    assert calls[2]["id"]
    assert all(_PORTABLE_ID.match(tc["id"]) for tc in calls)
    assert [act.tool_call_id for act in turn.actions] == [
        calls[0]["id"], calls[1]["id"], calls[2]["id"],
    ]

    session = type("S", (), {"_history": [], "_synthetic_tool_call_seq": 0})()
    _t1, c1, _ = parse_native_tool_turn(
        "", [_tc("read_file", {"path": "a.txt"}, tc_id="")], "", schema,
        session=session,
    )
    _t2, c2, _ = parse_native_tool_turn(
        "",
        [{"type": "function", "function": {
            "name": "read_file",
            "arguments": json.dumps({"path": "b.txt"}),
        }}],
        "",
        schema,
        session=session,
    )
    assert c1[0]["id"] != c2[0]["id"]
    assert all(_PORTABLE_ID.match(i) for i in (c1[0]["id"], c2[0]["id"]))


def test_missing_provider_tool_call_ids_persist_paired_and_portable(
    tmp_path, monkeypatch,
):
    (tmp_path / "repo").mkdir(exist_ok=True)
    (tmp_path / "repo" / "a.txt").write_text("A", encoding="utf-8")
    (tmp_path / "repo" / "b.txt").write_text("B", encoding="utf-8")
    (tmp_path / "repo" / "c.txt").write_text("C", encoding="utf-8")
    (tmp_path / "repo" / "d.txt").write_text("D", encoding="utf-8")

    step1 = [
        _tc("read_file", {"path": "a.txt"}, tc_id=""),
        {
            "type": "function",
            "function": {
                "name": "read_file",
                "arguments": json.dumps({"path": "b.txt"}),
            },
        },
    ]
    step2 = [
        _tc("read_file", {"path": "c.txt"}, tc_id=""),
        _tc("read_file", {"path": "d.txt"}, tc_id="keep_me"),
    ]
    snapshot1 = copy.deepcopy(step1)
    snapshot2 = copy.deepcopy(step2)

    session = _session(
        tmp_path,
        [
            {"tool_calls": step1},
            {"tool_calls": step2},
            {"text": "Done reading."},
        ],
        visible=["read_file"],
        monkeypatch=monkeypatch,
    )
    list(session.send("read the notes"))

    assert step1 == snapshot1
    assert step2 == snapshot2

    assistants = [
        m for m in session._history
        if m.get("role") == "assistant" and m.get("tool_calls")
    ]
    assert len(assistants) == 2
    ids1 = [tc["id"] for tc in assistants[0]["tool_calls"]]
    ids2 = [tc["id"] for tc in assistants[1]["tool_calls"]]
    all_ids = ids1 + ids2
    assert len(all_ids) == 4
    assert len(set(all_ids)) == 4
    assert ids2[1] == "keep_me"
    assert all(_PORTABLE_ID.match(i) for i in all_ids)

    tools = [m for m in session._history if m.get("role") == "tool"]
    assert [m.get("tool_call_id") for m in tools] == all_ids

    session._sanitize_tool_pairs()
    tools_after = [m for m in session._history if m.get("role") == "tool"]
    assert [m.get("tool_call_id") for m in tools_after] == all_ids
    persisted = [
        tc["id"]
        for m in session._history
        if m.get("role") == "assistant"
        for tc in (m.get("tool_calls") or [])
    ]
    assert persisted == all_ids

    outbound = session._messages_for_provider()
    out_ids = [
        tc["id"]
        for m in outbound
        if m.get("role") == "assistant"
        for tc in (m.get("tool_calls") or [])
    ]
    assert len(out_ids) == 4
    assert len(set(out_ids)) == 4
    assert all(_PORTABLE_ID.match(i) for i in out_ids)
    _assert_adjacent_pairs_match(outbound)


def test_parse_native_tool_turn_recovers_xml_from_thought():
    """Qwen thought dumps <tool_call> XML; recover into the native executor."""
    schema = [
        {"type": "function", "function": {"name": "query_wiki"}},
        {"type": "function", "function": {"name": "web_fetch"}},
    ]
    thought = (
        "Next I will look up prior notes and fetch the docs.\n"
        "<tool_call>\n"
        '{"name": "query_wiki", "arguments": {"question": "prior findings on example service"}}\n'
        "</tool_call>\n"
        "<tool_call>\n"
        '{"name": "web_fetch", "arguments": {"url": "https://example.com/docs"}}\n'
        "</tool_call>\n"
    )
    turn, calls, content = parse_native_tool_turn(
        "I'll look that up.", [], thought, schema,
    )
    assert [act.kind for act in turn.actions] == ["query_wiki", "web_fetch"]
    assert turn.actions[0].arguments.get("question") == "prior findings on example service"
    assert turn.actions[1].url == "https://example.com/docs"
    assert [tc["function"]["name"] for tc in calls] == ["query_wiki", "web_fetch"]
    assert content == "I'll look that up."
    assert turn.say == "I'll look that up."
    assert turn.thinking == thought
