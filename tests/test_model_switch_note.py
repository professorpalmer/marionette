"""The model switch note reaches the provider messages and nothing else."""
from __future__ import annotations

import copy
import json
from types import SimpleNamespace

import pytest

from harness.conversation import ConversationalSession
from harness.model_switch_note import (
    NOTE_TEMPLATE,
    apply_switch_notes,
    display_model_id,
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


def test_note_text_names_full_ids_when_the_display_ids_are_equal():
    assert note_text("openrouter:openai/gpt-6", "openai:gpt-6") == NOTE_TEMPLATE.format(
        old="openrouter:openai/gpt-6", new="openai:gpt-6")
    history, display = _history(("i1", "p:a/x"), ("i2", "q:b/x"))
    notes = switch_notes(history, display, "q:b/x")
    assert list(notes.values()) == [NOTE_TEMPLATE.format(old="p:a/x", new="q:b/x")]


def test_note_text_uses_display_ids():
    assert display_model_id(A) == "deepseek-v4.1-flash"
    assert display_model_id("local:host/models/qwen") == "qwen"
    assert display_model_id("plain-model") == "plain-model"
    assert NOTE_AB == (
        "Note: the model changed here from deepseek-v4.1-flash to gpt-6.1-sol. "
        "The assistant replies before this point came from deepseek-v4.1-flash."
    )


def test_no_switch_gives_no_note():
    history, display = _history(("i1", A), ("i2", A), ("i3", A))
    assert switch_notes(history, display, A) == {}
    assert apply_switch_notes(history, display, A) is history


def test_one_switch_puts_one_note_before_its_prompt():
    history, display = _history(("i1", A), ("i2", A), ("i3", B))
    assert switch_notes(history, display, B) == {4: NOTE_AB}
    before = copy.deepcopy(history)
    out = apply_switch_notes(history, display, B)
    assert out[4]["content"] == NOTE_AB + "\n\nprompt 2"
    assert _count(out) == 1
    assert history == before  # stored rows do not change


def test_a_to_b_to_a_gives_two_notes():
    history, display = _history(("i1", A), ("i2", B), ("i3", A))
    assert switch_notes(history, display, A) == {2: NOTE_AB, 4: NOTE_BA}


def test_unknown_model_gives_no_note_and_keeps_last_known():
    history, display = _history(("i1", None), ("i2", B))
    assert switch_notes(history, display, B) == {}
    # A prompt with no model between two known models is skipped, like the UI.
    history, display = _history(("i1", A), ("i2", None), ("i3", B))
    assert switch_notes(history, display, B) == {4: NOTE_AB}


def test_effort_only_change_gives_no_note(monkeypatch):
    # The effort is not part of the recorded model id.
    history, display = _history(("i1", A), ("i2", A))
    monkeypatch.setenv("HARNESS_REASONING_EFFORT", "high")
    assert switch_notes(history, display, A) == {}


def test_steer_row_never_starts_a_switch():
    history, display = _history(("i1", A), ("i2", A))
    history.append({"role": "user", "content": "steer", "input_id": "s1"})
    display.append({"type": "message", "role": "user", "text": "steer",
                    "input_id": "s1", "steer": True})
    assert switch_notes(history, display, B) == {}


def test_current_turn_with_no_display_row_uses_current_model():
    history, display = _history(("i1", A))
    history.append({"role": "user", "content": "now", "_user_request": True})
    assert switch_notes(history, display, B) == {2: NOTE_AB}
    assert switch_notes(history, display, A) == {}


def test_after_compaction_kept_prompt_keeps_its_note_once():
    history, display = _history(("i1", A), ("i2", A), ("i3", B), ("i4", B))
    # Compaction folds the first two prompts into the residual. The display
    # transcript keeps every prompt.
    residual = {"role": "user", "content": "summary\n\n## Requests", "_compressed_summary": True}
    compacted = [residual] + history[4:]
    notes = switch_notes(compacted, display, B)
    assert notes == {1: NOTE_AB}
    out = apply_switch_notes(compacted, display, B)
    assert _count(out) == 1
    assert "Note:" not in out[0]["content"]  # the residual never has a note


def test_after_compaction_that_spans_the_switch_no_note_repeats():
    history, display = _history(("i1", A), ("i2", B), ("i3", B))
    residual = {"role": "user", "content": "summary", "_compressed_summary": True}
    compacted = [residual] + history[4:]
    assert switch_notes(compacted, display, B) == {}


def test_residual_requests_never_carry_a_note():
    from harness.working_set import requests_for_residual

    history, display = _history(("i1", A), ("i2", B))
    out = apply_switch_notes(history, display, B)
    assert _count(out) == 1
    # Compaction reads the stored history, which has no note.
    assert all("Note:" not in text for text in requests_for_residual(history))


def test_multimodal_prompt_gets_a_text_part_first():
    history, display = _history(("i1", A), ("i2", B))
    parts = [{"type": "text", "text": "look"}, {"type": "image_url", "image_url": {"url": "x"}}]
    history[2]["content"] = parts
    out = apply_switch_notes(history, display, B)
    assert out[2]["content"][0] == {"type": "text", "text": NOTE_AB}
    assert out[2]["content"][1:] == parts
    assert history[2]["content"] is parts and len(parts) == 2


def test_same_history_gives_same_bytes():
    history, display = _history(("i1", A), ("i2", B), ("i3", A))
    first = json.dumps(apply_switch_notes(history, display, A))
    second = json.dumps(apply_switch_notes(copy.deepcopy(history), copy.deepcopy(display), A))
    assert first == second


# --- The one seam: ConversationalSession._messages_for_provider ---


def _outbound(prompts, current):
    history, display = _history(*prompts)
    session = SimpleNamespace(
        _history=[{"role": "system", "content": "sys"}] + history,
        _display_transcript=display,
        config=SimpleNamespace(driver=current),
        _sanitize_tool_pairs=lambda: None,
        _wire_history=lambda rows: rows,
    )
    before = copy.deepcopy(session._history)
    out = ConversationalSession._messages_for_provider(session)
    assert session._history == before
    return out


def test_seam_adds_note_and_strips_private_keys():
    out = _outbound((("i1", A), ("i2", B)), B)
    assert _count(out) == 1
    assert out[2] == {"role": "user", "content": NOTE_AB + "\n\nprompt 1"}


@pytest.fixture
def _no_keys(monkeypatch):
    for name in ("OPENAI_API_KEY", "ANTHROPIC_API_KEY", "GEMINI_API_KEY",
                 "OPENAI_CODEX_TOKEN"):
        monkeypatch.setenv(name, "test-key-not-real")


def _driver_bodies():
    from pmharness.drivers.anthropic import AnthropicDriver
    from pmharness.drivers.codex_responses import CodexResponsesDriver
    from pmharness.drivers.gemini import GeminiDriver
    from pmharness.drivers.openai_compat import OpenAICompatDriver

    return {
        "openai_compat": lambda m: OpenAICompatDriver(
            "o", "gpt-6.1-sol", "http://127.0.0.1:9/v1", "OPENAI_API_KEY",
        )._build_chat_body(m, system="sys"),
        "anthropic": lambda m: AnthropicDriver("a", "claude-opus-5-5")._build_body(m, system="sys"),
        "gemini": lambda m: GeminiDriver("g", "gemini-4-argon")._chat_body(m, None, "sys"),
        "responses": lambda m: CodexResponsesDriver("r", "gpt-6.1-sol")._build_body(m, system="sys"),
    }


@pytest.mark.parametrize("path", ["openai_compat", "anthropic", "gemini", "responses"])
def test_each_driver_body_has_the_note_once(path, _no_keys):
    out = _outbound((("i1", A), ("i2", A), ("i3", B)), B)
    body = _driver_bodies()[path](out)
    assert _count(body) == 1, body
    text = json.dumps(body)
    assert text.index("Note: the model changed here") < text.index("prompt 2")
    assert text.index("reply 1") < text.index("Note: the model changed here")


@pytest.mark.parametrize("path", ["openai_compat", "anthropic", "gemini", "responses"])
def test_each_driver_body_has_no_note_without_switch(path, _no_keys):
    out = _outbound((("i1", A), ("i2", A)), A)
    assert _count(_driver_bodies()[path](out)) == 0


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


def test_headless_exec_request_has_the_note_once(tmp_path, monkeypatch):
    """`harness exec` uses the same seam: a resumed history on model A."""
    import harness.conversation as conversation
    from harness import exec_cmd

    pilot = _RecordingPilot()
    real = conversation.ConversationalSession

    class _Seeded(real):
        def __init__(self, cfg):
            super().__init__(cfg)
            history, display = _history(("old-1", A))
            self._history.extend(history)
            self._display_transcript.extend(display)
            self.pilot = pilot

    monkeypatch.setattr(conversation, "ConversationalSession", _Seeded)
    monkeypatch.setenv("HARNESS_STATE_DIR", str(tmp_path / "state"))
    repo = tmp_path / "repo"
    repo.mkdir()
    code = exec_cmd.run_exec(["--pilot", B, "--repo", str(repo), "headless task"])
    assert code == 0
    request = _last_call_for(pilot, "headless task")
    assert _count(request) == 1
    assert note_text(A, B) in json.dumps(request)
