import pytest

from harness.config import HarnessConfig
from harness.conversation import ConversationalSession

# Clears the production min-compactable floor so small fixture histories still
# exercise the summarizer path; quality-guard coverage lives in
# test_compaction_quality_guards.py.
_GOOD_SUMMARY = (
    "## Historical Task Snapshot\n"
    "Compaction fixture summary with enough seed characters to pass guards.\n"
    "## Resolved\nPrior turns were compacted for the unit test.\n"
    "## Pending / Open Questions\nNone.\n"
    "## Key Facts / Decisions / Files\ntests/test_compaction.py\n"
)


@pytest.fixture(autouse=True)
def _allow_small_fixture_compaction(monkeypatch):
    monkeypatch.setattr("harness.compaction_mixin.MIN_COMPACTABLE_TOKENS", 0)
    # These tests exercise the paid summarizer path, not the catalog default.
    monkeypatch.setenv("HARNESS_COMPACTION_RESIDUAL", "summary")


class MockDriverResponse:
    def __init__(self, text="", error=None, tokens_out=10):
        self.text = text
        self.error = error
        self.tokens_out = tokens_out


class MockPilot:
    def fork_for_compaction(self, *, model):
        from copy import copy
        local = copy(self)
        if model:
            local.model = model
        return local

    name = "mock"
    def __init__(self, return_text=_GOOD_SUMMARY):
        self.return_text = return_text
        self.chat_calls = []
        self.complete_calls = []

    def chat(self, messages, tools=None, system=None):
        self.chat_calls.append((messages, system))
        return MockDriverResponse(text=self.return_text)

    def complete(self, prompt, system=None):
        self.complete_calls.append((prompt, system))
        return MockDriverResponse(text=self.return_text)



def test_maybe_compact_history_above_trigger():
    # Budget = 1000, trigger = 750, target = 500
    cfg = HarnessConfig(max_context_tokens=1000)
    s = ConversationalSession(cfg)
    s._history[0]["content"] = "sys"
    s.pilot = MockPilot(_GOOD_SUMMARY)  # type: ignore
    
    # Let's add many large messages so we exceed 750 tokens
    # (need > 3000 chars total)
    for i in range(10):
        s._history.append({"role": "user", "content": f"User message number {i}: " + ("A" * 150)})
        s._history.append({"role": "assistant", "content": f"Assistant response number {i}: " + ("B" * 150)})
        
    before_tokens = s._estimate_context_tokens()
    assert before_tokens > 750
    
    original_system = s._history[0]["content"]
    
    events = list(s._maybe_compact_history())
    assert len(events) == 2
    assert events[0].kind == "compacting"
    assert events[1].kind == "compaction"
    
    # Verify that the system message is completely unchanged
    assert s._history[0]["role"] == "system"
    assert s._history[0]["content"] == original_system
    
    # The middle block should be replaced by exactly ONE summary message (which is at index 1)
    assert s._history[1]["role"] == "user"
    assert "[Earlier conversation summarized to fit context]" in s._history[1]["content"]
    assert "Compaction fixture summary" in s._history[1]["content"]
    
    # The recent messages at the end should be preserved verbatim
    # Let's check that the very last message is untouched
    assert s._history[-1]["role"] == "assistant"
    assert s._history[-1]["content"].startswith("Assistant response number 9:")
    
    after_tokens = s._estimate_context_tokens()
    assert after_tokens <= 500


def test_compaction_clears_stale_prompt_token_telemetry():
    """A stale provider prompt-token count must not mask the reduction.

    ``_estimate_context_tokens()`` uses billed usage plus heuristic growth;
    after compaction the "real" number still describes the PRE-compaction
    history, so keeping it would report after_tokens == before_tokens and
    the pressure advisor would never clear.
    """
    cfg = HarnessConfig(max_context_tokens=1000)
    s = ConversationalSession(cfg)
    s._history[0]["content"] = "sys"
    s.pilot = MockPilot(_GOOD_SUMMARY)  # type: ignore

    for i in range(10):
        s._history.append({"role": "user", "content": f"User message number {i}: " + ("A" * 150)})
        s._history.append({"role": "assistant", "content": f"Assistant response number {i}: " + ("B" * 150)})

    # Simulate a billed turn that reported the (large) pre-compaction prompt.
    s._last_prompt_tokens = 5000
    assert s._estimate_context_tokens() == 5000

    events = list(s._maybe_compact_history(force=True))
    assert [e.kind for e in events] == ["compacting", "compaction"]

    assert s._last_prompt_tokens == 0
    payload = events[-1].data
    assert payload["before_tokens"] == 5000
    assert payload["after_tokens"] < payload["before_tokens"]
    assert payload.get("mode") == "llm"
    # The live estimate now reflects the compacted history, not the stale real.
    assert s._estimate_context_tokens() == payload["after_tokens"]


def test_fallback_truncation_on_pilot_failure():
    cfg = HarnessConfig(max_context_tokens=1500)
    s = ConversationalSession(cfg)
    s._history[0]["content"] = "sys"
    
    # Mock pilot that returns error
    class ErrorPilot:
        def fork_for_compaction(self, *, model):
            from copy import copy
            local = copy(self)
            if model:
                local.model = model
            return local

        name = "mock"
        def chat(self, messages, tools=None, system=None):
            return MockDriverResponse(error="Simulated LLM error")
            
    s.pilot = ErrorPilot()  # type: ignore
    
    for i in range(24):
        s._history.append({"role": "user", "content": f"Msg {i}: " + ("A" * 200)})
        
    before_tokens = s._estimate_context_tokens()
    assert before_tokens > 1125
    
    events = list(s._maybe_compact_history())
    assert len(events) == 2
    assert events[0].kind == "compacting"
    assert events[1].kind == "compaction"
    assert events[1].data.get("mode") == "extractive"
    
    # Verify we compacted and didn't crash
    assert s._history[1]["role"] == "user"
    assert "[Earlier conversation summarized to fit context]" in s._history[1]["content"]
    assert "middle messages compressed to task facts" in s._history[1]["content"]
    assert "## Historical Task Snapshot" in s._history[1]["content"]
    assert "## Key Facts / Decisions / Files" in s._history[1]["content"]
    
    after_tokens = s._estimate_context_tokens()
    assert after_tokens <= 750


def test_short_history_huge_prior_summary_compacts(monkeypatch):
    """sys + huge prior summary + few recent turns must re-compact (not early-return)."""
    monkeypatch.setattr("harness.compaction_mixin.MIN_COMPACTABLE_TOKENS", 0)
    cfg = HarnessConfig(max_context_tokens=4000)
    s = ConversationalSession(cfg)
    s.pilot = MockPilot(_GOOD_SUMMARY)  # type: ignore
    s._history = [
        {"role": "system", "content": "sys"},
        {
            "role": "user",
            "content": "[Earlier conversation summarized to fit context]\n" + ("OLD " * 4000),
            "_compressed_summary": True,
        },
        {"role": "user", "content": "latest ask " + ("x" * 200)},
        {"role": "assistant", "content": "latest answer " + ("y" * 200)},
    ]
    before = s._estimate_context_tokens()
    assert before > int(4000 * 0.75)

    events = list(s._maybe_compact_history(force=True))
    assert [e.kind for e in events] == ["compacting", "compaction"]
    assert s._history[0]["role"] == "system"
    assert s._history[1].get("_compressed_summary") is True
    assert "Compaction fixture summary" in s._history[1]["content"]
    # One state doc: never re-wrap the prior summary.
    assert "PREVIOUS HISTORICAL CONVERSATION SUMMARY:" not in s._history[1]["content"]
    after = s._estimate_context_tokens()
    assert after < before
    assert s._last_compaction_attempt.get("reason") == "ok"



def test_adaptive_tail_keeps_tool_pairs_intact(monkeypatch):
    monkeypatch.setattr("harness.compaction_mixin.MIN_COMPACTABLE_TOKENS", 0)
    cfg = HarnessConfig(max_context_tokens=2000)
    s = ConversationalSession(cfg)
    s.pilot = MockPilot(_GOOD_SUMMARY)  # type: ignore
    s._history = [
        {"role": "system", "content": "sys"},
        {
            "role": "user",
            "content": "[Earlier conversation summarized to fit context]\n" + ("P" * 4000),
            "_compressed_summary": True,
        },
        {"role": "user", "content": "old " + ("A" * 2000)},
        {"role": "assistant", "content": "old-a " + ("B" * 2000)},
        {"role": "user", "content": "please read"},
        {
            "role": "assistant",
            "content": "calling",
            "tool_calls": [{
                "id": "call_keep",
                "type": "function",
                "function": {"name": "read_file", "arguments": "{}"},
            }],
        },
        {"role": "tool", "tool_call_id": "call_keep", "content": "tool body " + ("T" * 500)},
        {"role": "assistant", "content": "done with tool"},
    ]
    events = list(s._maybe_compact_history(force=True))
    assert any(e.kind == "compaction" for e in events)
    kept = s._history[2:]
    tool_ids_in_kept = {
        m.get("tool_call_id") for m in kept if m.get("role") == "tool"
    }
    assistant_call_ids = set()
    for m in kept:
        for tc in m.get("tool_calls") or []:
            if tc.get("id"):
                assistant_call_ids.add(tc["id"])
    # No orphaned tool results in the kept window.
    assert tool_ids_in_kept <= assistant_call_ids



def test_context_usage():
    cfg = HarnessConfig(max_context_tokens=5000)
    s = ConversationalSession(cfg)
    s._history[0]["content"] = "This is base system content."
    
    # Let's add some simulated conversation turns
    s._history.append({"role": "user", "content": "Hello computer"})
    s._history.append({"role": "user", "content": "Summary of prior discussion", "_compressed_summary": True})
    
    usage = s.get_context_usage()
    assert isinstance(usage, dict)
    assert "total" in usage
    assert "limit" in usage
    assert "categories" in usage
    assert usage["limit"] == 5000
    
    # Check that we have the 8 requested categories
    cats = {c["name"]: c["tokens"] for c in usage["categories"]}
    expected_keys = [
        "System prompt", "Tool definitions", "Rules", "Skills", 
        "MCP", "Subagent", "Summarized conversation", "Conversation"
    ]
    for key in expected_keys:
        assert key in cats
        
    assert cats["Summarized conversation"] > 0
    assert cats["Conversation"] > 0
    assert cats["Subagent"] == 0



@pytest.mark.resource_soak
def test_million_token_window_keeps_bounded_tail_and_reduces_large_session():
    cfg = HarnessConfig(max_context_tokens=1_048_576)
    session = ConversationalSession(cfg)
    session.pilot = MockPilot(_GOOD_SUMMARY)  # type: ignore
    session._history[0]["content"] = "system"
    # About 215k heuristic tokens. The old 25%-of-window tail (262k) selected
    # only a tiny middle and returned summary_rejected.
    for i in range(62):
        session._history.append({
            "role": "user" if i % 2 == 0 else "assistant",
            "content": f"turn {i}\n" + ("x" * 13_850),
        })

    before = session._estimate_context_tokens()
    assert 200_000 < before < 240_000
    events = list(session._maybe_compact_history(force=True))

    assert [event.kind for event in events] == ["compacting", "compaction"]
    assert session._estimate_context_tokens() < before * 0.5
    assert session._history[-1]["content"].startswith("turn 61")



def test_pre_summarizer_registers_spill_pointer(monkeypatch, tmp_path):
    """Truncating for summary must register/retain a spill:// handle."""
    monkeypatch.setattr("harness.compaction_mixin.MIN_COMPACTABLE_TOKENS", 0)
    # Below-floor bodies would skip offload; force the gate open for this unit.
    monkeypatch.setattr("harness.offload_policy.should_offload", lambda *_a, **_k: True)
    cfg = HarnessConfig(max_context_tokens=4000, state_dir=str(tmp_path))
    session = ConversationalSession(cfg)
    session.harness_session_id = "sess-spill"
    session.pilot = MockPilot(_GOOD_SUMMARY)  # type: ignore

    tool_body = "START-" + ("X" * 5000) + "-END_UNIQUE_42"
    session._history = [
        {"role": "system", "content": "sys"},
        {"role": "user", "content": "run tool " + ("u" * 800)},
        {
            "role": "assistant",
            "content": "calling",
            "tool_calls": [{
                "id": "call_spill",
                "type": "function",
                "function": {"name": "run_command", "arguments": "{}"},
            }],
        },
        {"role": "tool", "tool_call_id": "call_spill", "content": tool_body},
        {"role": "assistant", "content": "done " + ("a" * 800)},
        {"role": "user", "content": "recent " + ("r" * 200)},
        {"role": "assistant", "content": "ok " + ("k" * 200)},
    ]

    list(session._maybe_compact_history(force=True))
    summarizer_input = session.pilot.chat_calls[0][0][0]["content"]
    assert "spill://sess-spill/call_spill" in summarizer_input
    assert "END_UNIQUE_42" in summarizer_input  # tail retained
