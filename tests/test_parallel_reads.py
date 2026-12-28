import os
import tempfile
from harness.config import HarnessConfig
from harness.conversation import ConversationalSession

class _FakePilotWithActions:
    name = "fake_actions"
    def __init__(self, actions):
        self.actions = actions
        self.calls = 0

    def chat(self, messages, tools=None, system=None):
        from pmharness.drivers.openai_compat import DriverResponse
        self.calls += 1
        import json
        if self.calls == 1:
            txt = json.dumps({
                "say": "Executing actions.",
                "actions": self.actions
            })
        else:
            txt = json.dumps({
                "say": "Done.",
                "actions": []
            })
        return DriverResponse(text=txt, tokens_out=10, latency_ms=1.0)



def test_parallel_reads_confinement_rejected():
    # (b) a protected read outside the repo root is rejected in the parallel path
    temp_dir = tempfile.mkdtemp()
    
    cfg = HarnessConfig(driver="stub-oracle-v2", state_dir=tempfile.mkdtemp())
    cfg.repo = temp_dir
    s = ConversationalSession(cfg)
    outside = os.path.join(tempfile.mkdtemp(), ".ssh", "outside.txt")
    os.makedirs(os.path.dirname(outside))
    with open(outside, "w") as f:
        f.write("outside")

    # Let's request a read_file outside the repository
    actions = [
        {"kind": "read_file", "path": outside},
        {"kind": "read_file", "path": "file1.txt"}  # needs 2+ reads to trigger prefetch
    ]
    s.pilot = _FakePilotWithActions(actions)
    
    events = list(s.send("run safe reads"))
    
    ar_events = [e for e in events if e.kind == "action_result"]
    assert len(ar_events) == 2
    
    # First action (outside.txt) should be rejected
    assert ar_events[0].data["id"] == "a1"
    assert "error" in ar_events[0].data
    error = ar_events[0].data["error"]
    assert f"Protected path: requested path {outside!r}" in error
    assert "credential location" in error


def test_parallel_reads_mixed_with_write():
    # (c) a turn mixing read_file + write_file applies the write correctly and reads are still correct (ordering preserved)
    temp_dir = tempfile.mkdtemp()
    
    file1_path = os.path.join(temp_dir, "file1.txt")
    file2_path = os.path.join(temp_dir, "file2.txt")
    with open(file1_path, "w") as f:
        f.write("file1 init")
    with open(file2_path, "w") as f:
        f.write("file2 init")
        
    cfg = HarnessConfig(driver="stub-oracle-v2", state_dir=tempfile.mkdtemp())
    cfg.repo = temp_dir
    s = ConversationalSession(cfg)
    
    actions = [
        {"kind": "read_file", "path": "file1.txt"},
        {"kind": "write_file", "path": "file3.txt", "content": "file3 written content"},
        {"kind": "read_file", "path": "file2.txt"},
    ]
    s.pilot = _FakePilotWithActions(actions)
    
    events = list(s.send("run mixed turn"))
    
    ar_events = [e for e in events if e.kind == "action_result"]
    assert len(ar_events) == 3
    
    # Verify the write file was applied
    file3_actual_path = os.path.join(temp_dir, "file3.txt")
    assert os.path.exists(file3_actual_path)
    with open(file3_actual_path, "r") as f:
        assert f.read() == "file3 written content"
        
    # Verify order and values. MICRO/STANDARD file edits may append a
    # verify-remind user message after the action results; ignore it here.
    from harness.tool_requirement import SoftToolRequirement

    remind = SoftToolRequirement.remind_message()
    user_inputs_and_tools = [
        h for h in s._history
        if h["role"] in ("user", "tool")
        and h != s._history[1]
        and remind not in (h.get("content") or "")
    ]
    assert len(user_inputs_and_tools) == 3
    
    assert "file1 init" in user_inputs_and_tools[0]["content"]
    assert "successfully wrote" in user_inputs_and_tools[1]["content"]
    assert "file3.txt" in user_inputs_and_tools[1]["content"]
    assert "file2 init" in user_inputs_and_tools[2]["content"]
