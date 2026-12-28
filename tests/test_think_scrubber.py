"""StreamingThinkScrubber — Hermes lift for split-delta think tags."""
from __future__ import annotations

from pmharness.think_scrubber import StreamingThinkScrubber


def test_split_think_tags_do_not_leak():
    s = StreamingThinkScrubber()
    assert s.feed("<think>") == ""
    assert s.feed("secret plan") == ""
    assert s.feed("</think>") == ""
    assert s.feed("Visible answer") == "Visible answer"
    assert s.flush() == ""



def test_prose_mention_not_stripped():
    s = StreamingThinkScrubber()
    text = "Please use <think> tags here carefully."
    assert s.feed(text) == text
