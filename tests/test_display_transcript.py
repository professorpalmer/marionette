
from harness.config import HarnessConfig
from harness.conversation import ConversationalSession

_TRAILER_SAMPLE = (
    "\n\n[context for this turn]\n"
    "CODEGRAPH HAS ALREADY BEEN QUERIED FOR THIS TASK. The relevant "
    "symbols are below.\n\n## CodeGraph\n- **Foo**\n"
)

class MockDriverResponse:
    def __init__(self, text="", error=None, tokens_out=10):
        self.text = text
        self.error = error
        self.tokens_out = tokens_out
        self.meta = {}

class MockPilot:
    name = "mock"
    def __init__(self, return_text="Sure, I can help you with that."):
        self.return_text = return_text
        self.chat_calls = []

    def chat(self, messages, tools=None, system=None):
        self.chat_calls.append((messages, system))
        # Return a valid JSON envelope representation of pilot turn if not native,
        # or a clean text response.
        return MockDriverResponse(text='{"say": "Sure, I can help you with that.", "actions": []}')

def test_display_transcript_accumulation():
    cfg = HarnessConfig(driver='test-model')
    session = ConversationalSession(cfg)
    session.pilot = MockPilot()  # type: ignore

    # Send a user message and run the pilot loop
    events = list(session.send("how do I build a wooden table?"))
    
    # Check that display transcript has correct user message and clean assistant message
    display = session.export_display_transcript()
    assert len(display) == 2
    from harness.input_receipts import session_input_store
    input_id, = session._history[1]['input_ids']
    receipt = session_input_store(session).get(input_id)
    assert receipt['id'] == input_id
    assert receipt['original_text'] == "how do I build a wooden table?"
    assert receipt['status'] == 'injected'
    assert all(isinstance(row.pop("ts"), int) for row in display)
    assert display[0] == {"type": "message", "role": "user", "text": "how do I build a wooden table?", "input_id": input_id, "model": session.config.driver}
    assert display[1] == {"type": "message", "role": "assistant", "text": "Sure, I can help you with that."}

    # Verify that the raw history has the raw pilot output formatting
    history = session.export_history()
    assert len(history) == 2
    assert history[0]["role"] == "user"
    assert history[1]["role"] == "assistant"
    # It has the full clean say text or the acting fallback
    assert history[1]["content"] == "Sure, I can help you with that."


def test_load_history_handles_both_formats():
    cfg = HarnessConfig()
    
    # 1. New dictionary format
    session_new = ConversationalSession(cfg)
    history_data = [
        {"role": "user", "content": "raw user"},
        {"role": "assistant", "content": "raw assistant"}
    ]
    display_data = [
        {"role": "user", "text": "clean user"},
        {"role": "assistant", "text": "clean assistant"}
    ]
    job_ids_data = ["job_123"]
    
    session_new.load_history({
        "history": history_data,
        "display": display_data,
        "job_ids": job_ids_data
    })
    
    assert session_new.export_history() == history_data
    assert session_new.export_display_transcript() == display_data
    assert session_new._session_job_ids == job_ids_data

    # 2. Legacy list format (for backward compatibility)
    session_legacy = ConversationalSession(cfg)
    session_legacy.load_history(history_data)
    
    assert session_legacy.export_history() == history_data
    assert session_legacy.export_display_transcript() == [
        {"type": "message", "role": "user", "text": "raw user"},
        {"type": "message", "role": "assistant", "text": "raw assistant"},
    ]
    assert session_legacy._session_job_ids == []



def test_export_display_strips_trailer_history_keeps_it():
    """Display/UI scrub; pilot history must retain the append-only trailer."""
    cfg = HarnessConfig()
    session = ConversationalSession(cfg)
    dirty = "hello" + _TRAILER_SAMPLE
    session.load_history({
        "history": [
            {"role": "user", "content": dirty},
            {"role": "assistant", "content": "ok"},
        ],
        "display": [
            {"type": "message", "role": "user", "text": dirty},
            {"type": "message", "role": "assistant", "text": "ok"},
        ],
        "job_ids": [],
    })

    history = session.export_history()
    assert history[0]["content"] == dirty
    assert "[context for this turn]" in history[0]["content"]
    assert "CODEGRAPH HAS ALREADY BEEN QUERIED" in history[0]["content"]

    display = session.export_display_transcript()
    assert display[0]["text"] == "hello"
    assert "[context for this turn]" not in display[0]["text"]
    assert "CODEGRAPH" not in display[0]["text"]
    # Stored display row is not mutated — only the export copy is scrubbed.
    assert session._display_transcript[0]["text"] == dirty
