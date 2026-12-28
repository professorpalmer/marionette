"""The model switch note reaches the provider messages and nothing else."""
from __future__ import annotations

import copy
import json


from harness.conversation import ConversationalSession
from harness.model_switch_note import (
    apply_switch_notes,
    note_text,
    switch_notes,
)

A = "openrouter:deepseek/deepseek-v4.1-flash"
B = "openrouter:openai/gpt-6.1-sol"
NOTE_AB = note_text(A, B)
NOTE_BA = note_text(B, A)


def _history(*prompts):
    """History and display rows. Each prompt is (input_id, model or None)."""
    history, display = [], []
    for index, (input_id, model) in enumerate(prompts):
        history.append({"role": "user", "content": "prompt %d" % index,
                        "_user_request": True, "input_ids": [input_id]})
        history.append({"role": "assistant", "content": "reply %d" % index})
        row = {"type": "message", "role": "user", "text": "prompt %d" % index,
               "input_id": input_id}
        if model:
            row["model"] = model
        display.append(row)
        display.append({"type": "message", "role": "assistant", "text": "reply %d" % index})
    return history, display


def _count(messages, needle="Note: the model changed here"):
    return json.dumps(messages).count(needle)



def test_current_turn_with_no_display_row_uses_current_model():
    history, display = _history(("i1", A))
    history.append({"role": "user", "content": "now", "_user_request": True})
    assert switch_notes(history, display, B) == {2: NOTE_AB}
    assert switch_notes(history, display, A) == {}



def test_multimodal_prompt_gets_a_text_part_first():
    history, display = _history(("i1", A), ("i2", B))
    parts = [{"type": "text", "text": "look"}, {"type": "image_url", "image_url": {"url": "x"}}]
    history[2]["content"] = parts
    out = apply_switch_notes(history, display, B)
    assert out[2]["content"][0] == {"type": "text", "text": NOTE_AB}
    assert out[2]["content"][1:] == parts
    assert history[2]["content"] is parts and len(parts) == 2



# --- The one seam: ConversationalSession._messages_for_provider ---



# --- End to end through send(), with a recording pilot ---


class _Response:
    def __init__(self, text):
        self.text = text
        self.error = None
        self.tokens_out = 1
        self.meta = {}


class _RecordingPilot:
    name = "recording"

    def __init__(self):
        self.calls = []

    def chat(self, messages, tools=None, system=None):
        self.calls.append(copy.deepcopy(messages))
        return _Response(json.dumps({"say": "done", "actions": []}))


def _last_call_for(pilot, prompt):
    calls = [c for c in pilot.calls if prompt in json.dumps(c)]
    assert calls
    return calls[-1]


def test_send_switch_reaches_request_once_and_not_the_store(tmp_path):
    from harness.config import HarnessConfig

    session = ConversationalSession(HarnessConfig(driver=A, state_dir=str(tmp_path)))
    pilot = _RecordingPilot()
    session.pilot = pilot
    list(session.send("first"))
    list(session.send("second"))
    session.config.driver = B
    list(session.send("third"))
    request = _last_call_for(pilot, "third")
    assert _count(request) == 1
    assert note_text(A, B) in json.dumps(request)
    text = json.dumps(request)
    assert text.index("Note: the model changed here") < text.index("third")
    assert text.index("second") < text.index("Note: the model changed here")
    # The next prompt on the same model keeps the one old note.
    list(session.send("fourth"))
    assert _count(_last_call_for(pilot, "fourth")) == 1
    # Stored history and display rows have no note.
    assert _count(session._history) == 0
    assert _count(session.export_display_transcript()) == 0
