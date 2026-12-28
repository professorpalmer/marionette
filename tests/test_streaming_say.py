"""Tests for StreamingSayExtractor -- real-time prose extraction from a streaming
pilot JSON envelope so text renders token-by-token instead of dumping at once."""
from harness.pilot import StreamingSayExtractor


def _run(chunks):
    ex = StreamingSayExtractor()
    return "".join(ex.feed(c) for c in chunks)



def test_escapes_decoded():
    # \n and escaped quotes inside the say value are decoded to real chars.
    full = '{"say": "Line one\\nLine \\"two\\"", "actions": []}'
    assert _run(list(full)) == 'Line one\nLine "two"'
