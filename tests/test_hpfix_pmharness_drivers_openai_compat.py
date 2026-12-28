"""Regression tests for think-tag scrubbing in OpenAI-compat streams."""

from __future__ import annotations

import json

from pmharness.drivers.openai_compat import _OpenAIChatSseAccumulator


def _stream_visible(*contents: str) -> str:
    out: list[str] = []
    acc = _OpenAIChatSseAccumulator(on_delta=out.append)
    for content in contents:
        chunk = {"choices": [{"index": 0, "delta": {"content": content}}]}
        acc.feed("data: " + json.dumps(chunk))
    acc.flush_scrubber()
    return "".join(out)


def test_char_with_longer_lowercase_before_think_block():
    # U+0130 lowercases to two chars; offsets must still match the original.
    assert _stream_visible("İ<think>x</think>ok") == "İok"
