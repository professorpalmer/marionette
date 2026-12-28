"""Tests for the deterministic large-output limiting helpers added to
harness/context_budget.py: head+tail preview, byte-aware sizing, dedupe
hashing, and multibyte safety. Import-pure, stdlib-only, deterministic."""


import pytest

from harness.context_budget import (
    BudgetConfig,
    spill_to_disk,
    maybe_persist_result,
    PERSISTED_OUTPUT_TAG,
)



@pytest.mark.parametrize("tool_name,tail_visible", [
    ("run_command", True),
    ("run_command_batch", True),
    ("run_ipython", True),
    ("read_file", False),
])
def test_tool_kind_decides_head_tail_for_random_provider_ids(tmp_path, tool_name, tail_visible):
    # Real ids are random (call_*, toolu_*): a failing pytest run must still
    # show its FAILED summary without an extra turn to open the spill file.
    content = "\n".join(f"test_{i} PASSED" for i in range(2000)) + "\nFAILED tests/test_x.py::test_y\n1 failed"
    config = BudgetConfig(max_result_chars=100, preview_chars=200)
    msg = maybe_persist_result(
        content=content,
        result_id="toolu_01AbCdEfGhIjKlMn",
        state_dir=str(tmp_path),
        config=config,
        tool_name=tool_name,
    )
    assert PERSISTED_OUTPUT_TAG in msg
    assert ("1 failed" in msg) is tail_visible



def test_spill_to_disk_accepts_gemini_thought_signature_ids(tmp_path):
    # LiteLLM puts a base64 thought signature in the Gemini tool call id.
    result_id = "call_10813725018200191628__thought__AY89a1+NaBmOL5/X9h3z=" + "A/b+" * 200
    content = "x" * 50_000
    path = spill_to_disk(content, result_id, str(tmp_path), dedupe=False)
    with open(path, encoding="utf-8") as fh:
        assert fh.read() == content
    name = path.rsplit("/", 1)[-1]
    assert name.startswith("call-") and len(name) < 100
    assert spill_to_disk(content, result_id, str(tmp_path), dedupe=False) == path
    assert spill_to_disk(content, "call_abc-1.2", str(tmp_path)).endswith("/call_abc-1.2.txt")
