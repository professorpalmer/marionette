"""Tests for the edit_file-loses-arguments fix: the native Anthropic driver must
get a generous output-token ceiling (not the 1024 default that truncated large
tool calls mid-arguments), and truncated streamed tool JSON must surface as
invalid (retryable) rather than silently empty."""



def test_max_tokens_env_override(monkeypatch):
    monkeypatch.setenv("HARNESS_MAX_TOKENS", "16000")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test")
    import importlib
    import harness.providers as prov
    importlib.reload(prov)
    d = prov.build_pilot("anthropic:claude-opus-4-8")
    assert getattr(d, "max_tokens", 0) == 16000


def test_truncated_tool_json_surfaces_as_invalid():
    """A streamed tool call whose JSON args are truncated must be flagged invalid
    by parse_tool_calls (so the model retries) -- NOT silently dropped to {}."""
    from harness.pilot import parse_tool_calls
    # Simulate a truncated edit_file: arguments cut off mid-JSON.
    truncated = [{
        "id": "toolu_x",
        "type": "function",
        "function": {"name": "edit_file", "arguments": '{"path": "f.py", "old_str": "abc", "new_str": "def gh'},
    }]
    actions = parse_tool_calls(truncated)
    assert len(actions) == 1
    assert actions[0].kind == "__invalid__"
    assert "truncated" in actions[0].content.lower() or "invalid" in actions[0].content.lower()
