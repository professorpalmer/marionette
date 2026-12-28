"""Gemini's OpenAI-compatible endpoint puts a tool call's thought signature in
``extra_content.google.thought_signature`` and refuses the next turn when the
call comes back without it. The stream merge kept only id, type and function,
so a streamed Gemini tool call lost the signature.
"""
from __future__ import annotations

import json

from pmharness.drivers.openai_compat import OpenAICompatDriver, _OpenAIChatSseAccumulator

_SIG = {"google": {"thought_signature": "c2lnbmF0dXJl"}}


def _line(delta, finish=None):
    return "data: " + json.dumps({"choices": [{"index": 0, "delta": delta, "finish_reason": finish}]})


def _streamed_calls():
    acc = _OpenAIChatSseAccumulator()
    acc.feed(_line({"tool_calls": [{"index": 0, "id": "call_1", "type": "function", "extra_content": _SIG,
                                    "function": {"name": "read_file", "arguments": "{\"path\":"}}]}))
    acc.feed(_line({"tool_calls": [{"index": 0, "function": {"arguments": " \"a.txt\"}"}}]}))
    acc.feed(_line({}, finish="tool_calls"))
    acc.feed("data: [DONE]")
    return acc.finalize()["tool_calls"]


def _history(calls):
    return [
        {"role": "user", "content": "read a.txt"},
        {"role": "assistant", "content": "", "tool_calls": calls},
        {"role": "tool", "tool_call_id": "call_1", "content": "hello"},
    ]


def _driver(model):
    return OpenAICompatDriver("local:e/%s" % model, model, "http://127.0.0.1:9/v1", "LOCAL_E_API_KEY")



def test_gemini_body_sends_the_signature_back():
    body = _driver("gemini-3.5-flash")._build_chat_body(_history(_streamed_calls()))
    assert body["messages"][1]["tool_calls"][0]["extra_content"] == _SIG
