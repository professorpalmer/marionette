"""Tests for the Thinking reasoning channel features."""
from harness.pilot import parse_pilot_turn



def test_clean_say_strips_log_and_echo_lines_from_parsed_thinking():
    # Unit test of clean_say on parsed thinking text. It removes [INFO] log lines
    # and USER: (run_command ...) echo lines and keeps the prose.
    from harness.text_clean import clean_say

    raw_thinking = "Analyzing code...\n[INFO] background task running\nUSER: (run_command 'ls')\nLet's write a file."
    t = parse_pilot_turn(f'{{"thinking":{repr(raw_thinking)}, "say":"Done", "actions":[]}}')
    assert t.thinking == raw_thinking

    assert clean_say(t.thinking) == "Analyzing code...\nLet's write a file."
