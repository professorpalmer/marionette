"""Same-session prompt persistence; unscoped legacy files remain read-only."""
import tempfile
from pathlib import Path

from harness.config import HarnessConfig
from harness.conversation import ConversationalSession


def _session(state_dir):
    session = ConversationalSession(HarnessConfig(state_dir=state_dir))
    session.harness_session_id = "persistence-test"
    return session


def test_enqueue_survives_restart_in_order():
    d = tempfile.mkdtemp()
    s = _session(d)
    s.enqueue_prompt("first")
    images = [str(Path(d) / name) for name in ('a.png', 'b.png')]
    for path in images:
        Path(path).write_bytes(b'original test image')
    s.enqueue_prompt("second", images=images, model="glm-5.2", upload_root=d)

    s2 = _session(d)
    assert s2.list_prompts() == []
    items = s2.held_prompts()
    assert [i["text"] for i in items] == ["first", "second"]
    assert items[0]["images"] == []
    assert items[0].get("model", "") == ""
    assert all(ref.startswith("input:persistence-test:") for ref in items[1]["images"])
    assert len(s2.input_receipts()[1]["attachments"]) == 2
    assert items[1]["model"] == "glm-5.2"
