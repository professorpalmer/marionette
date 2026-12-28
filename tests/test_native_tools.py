from __future__ import annotations
import tempfile
from typing import Any, Optional

from pmharness.reasoning import extract_reasoning
from pmharness.drivers.stub import StubDriver
from harness.config import HarnessConfig
from harness.conversation import ConversationalSession



def test_extract_reasoning():
    # Case 1: Direct reasoning field
    msg1 = {"reasoning": "I think this is step 1."}
    assert extract_reasoning(msg1) == "I think this is step 1."

    # Case 2: Direct reasoning_content field
    msg2 = {"reasoning_content": "I think this is step 2."}
    assert extract_reasoning(msg2) == "I think this is step 2."

    # Case 3: reasoning_details field (OpenRouter array of objects)
    msg3 = {
        "reasoning_details": [
            {"type": "thinking", "thinking": "Step 3 details."}
        ]
    }
    assert extract_reasoning(msg3) == "Step 3 details."

    # Case 4: Inline <think> tag fallback
    msg4 = {"content": "Hello! <think>Inside the think block.</think> Some prose."}
    assert extract_reasoning(msg4) == "Inside the think block."

    # None case
    msg_empty = {"content": "Hello! Just prose."}
    assert extract_reasoning(msg_empty) == ""

    phrase = "The user is greeting me again."
    assert extract_reasoning({
        "reasoning": phrase,
        "reasoning_content": phrase + "\n",
    }) == phrase
    assert extract_reasoning({
        "reasoning": phrase,
        "reasoning_content": phrase + "\n\n" + phrase,
    }) == phrase


def test_stub_driver_chat():
    driver = StubDriver()
    
    # First turn: should emit a deterministic tool call
    messages1 = [{"role": "user", "content": "How are you?"}]
    resp1 = driver.chat(messages1)
    assert resp1.meta["tool_calls"] is not None
    assert len(resp1.meta["tool_calls"]) == 1
    assert resp1.meta["tool_calls"][0]["function"]["name"] == "read_file"
    assert resp1.text == ""

    # Subsequent turn: has tool call in history, should return prose content
    messages2 = [
        {"role": "user", "content": "How are you?"},
        {
            "role": "assistant",
            "content": "",
            "tool_calls": resp1.meta["tool_calls"]
        },
        {"role": "tool", "tool_call_id": "call_stub_1", "content": "File content"}
    ]
    resp2 = driver.chat(messages2)
    assert not resp2.meta.get("tool_calls")
    assert "Based on the tool execution" in resp2.text



class _FakeInlinePilot:
    name = "fake-inline-pilot"
    
    def __init__(self):
        self.calls = 0

    def complete(self, task_prompt: str, *, system: Optional[str] = None) -> Any:
        from pmharness.drivers.openai_compat import DriverResponse
        return DriverResponse(text="")

    def chat(self, messages: list, *, tools: list | None = None, system: str | None = None) -> Any:
        from pmharness.drivers.openai_compat import DriverResponse
        self.calls += 1
        if self.calls == 1:
            # Emit an inline tool call with empty structured tool_calls
            return DriverResponse(
                text='<function=read_file>\n<parameter=path>\nAGENTS.md\n</parameter>\n</function>\n</tool_call>',
                tokens_out=15,
                latency_ms=1.0,
                meta={
                    "tool_calls": [],
                    "reasoning": "Checking AGENTS.md inline.",
                    "finish_reason": "stop"
                }
            )
        else:
            return DriverResponse(
                text="I have read AGENTS.md via inline fallback and it is clean.",
                tokens_out=20,
                latency_ms=1.0,
                meta={
                    "tool_calls": [],
                    "reasoning": "Now answering after inline execution.",
                    "finish_reason": "stop"
                }
            )



def test_conversation_inline_fallback_turn():
    cfg = HarnessConfig(driver="stub-oracle-v2", state_dir=tempfile.mkdtemp(), repo=tempfile.mkdtemp())
    s = ConversationalSession(cfg)
    s.pilot = _FakeInlinePilot()

    events = list(s.send("Please read AGENTS.md."))
    kinds = [e.kind for e in events]
    
    assert "thinking" not in kinds
    assert "action_start" in kinds
    assert "action_result" in kinds
    assert "message" in kinds
    assert kinds[-1] == "assistant_done"

    # Verify history structure: role: tool message was appended
    tool_msgs = [m for m in s._history if m.get("role") == "tool"]
    assert len(tool_msgs) == 1
    # Check that synthetic tool call ID is used
    assert tool_msgs[0]["tool_call_id"] == "call_inline_1"
    assert "File not found" in tool_msgs[0]["content"]

    # Verify assistant message has native tool_calls
    assistant_with_tools = [m for m in s._history if m.get("role") == "assistant" and m.get("tool_calls")]
    assert len(assistant_with_tools) == 1
    assert assistant_with_tools[0]["tool_calls"][0]["id"] == "call_inline_1"
