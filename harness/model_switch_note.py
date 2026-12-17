"""Model switch note for the provider messages.

The display transcript records the pilot model on each user prompt (the
``model`` key that ``input_receipts.user_display_row`` writes). The UI shows a
"Model switched" line from it. The model gets the same fact from this module:
when the provider messages are built, a short note goes directly before each
prompt whose model differs from the model of the prompt before it.

Rules:

- The note is only in the outbound copy. Stored history, display rows and
  transcript files do not change, so compaction summaries and residuals never
  hold a note and a note cannot double.
- A history prompt finds its model through its input ids in the display
  transcript. The display transcript keeps each prompt after a compaction, so
  the previous model of a kept prompt is correct also when the prompt before
  it is in the residual.
- A prompt with no recorded model is skipped. The last known model stays.
  This is the rule of the UI line.
- The current prompt with no display row uses the current pilot model.
- The same history and the same current model give the same bytes.
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional, Sequence, Tuple

NOTE_TEMPLATE = (
    "Note: the model changed here from {old} to {new}. "
    "The assistant replies before this point came from {old}."
)


def display_model_id(model: str) -> str:
    """The model id that the "Model switched" line shows.

    Same as ``shortPilotModelLabel`` in the webapp: the part after the first
    ``:``, then the leaf after the last ``/``. The UI cuts a long id for its
    width. The note keeps the full leaf.
    """
    raw = str(model or "").strip()
    if not raw:
        return ""
    name = raw.split(":", 1)[1] if ":" in raw else raw
    leaf = name.rsplit("/", 1)[-1] if "/" in name else name
    return leaf or name


def note_text(old: str, new: str) -> str:
    """The note for a switch from *old* to *new*.

    Two ids with the same display id (one model on two providers) keep their
    full ids, so the note names the change.
    """
    old_name, new_name = display_model_id(old), display_model_id(new)
    if old_name == new_name:
        old_name, new_name = str(old or "").strip(), str(new or "").strip()
    return NOTE_TEMPLATE.format(old=old_name, new=new_name)


def _input_ids(message: dict) -> List[str]:
    ids: List[str] = []
    single = message.get("input_id")
    if single:
        ids.append(str(single))
    for value in message.get("input_ids") or ():
        if value and str(value) not in ids:
            ids.append(str(value))
    return ids


def _display_prompts(display: Sequence[Any]) -> Tuple[Dict[str, int], List[Tuple[int, str]]]:
    """Index the display user rows.

    Returns the display position of each input id, and the ordered list of
    (position, model) for each prompt with a recorded model. Steer rows have
    no model, so they never start a switch.
    """
    positions: Dict[str, int] = {}
    models: List[Tuple[int, str]] = []
    for position, row in enumerate(display or ()):
        if not isinstance(row, dict) or row.get("role") != "user":
            continue
        input_id = row.get("input_id")
        if input_id:
            positions.setdefault(str(input_id), position)
        model = str(row.get("model") or "").strip()
        if model and not row.get("steer"):
            models.append((position, model))
    return positions, models


def _model_at(models: List[Tuple[int, str]], position: int) -> str:
    for at, model in models:
        if at == position:
            return model
    return ""


def _model_before(models: List[Tuple[int, str]], position: Optional[int]) -> str:
    last = ""
    for at, model in models:
        if position is not None and at >= position:
            break
        last = model
    return last


def switch_notes(
    messages: Sequence[Any],
    display: Sequence[Any],
    current_model: str = "",
) -> Dict[int, str]:
    """Map index in *messages* to the note text that goes before that prompt."""
    from .working_set import is_user_request

    positions, models = _display_prompts(display)
    requests = [i for i, m in enumerate(messages) if is_user_request(m)]
    notes: Dict[int, str] = {}
    for order, index in enumerate(requests):
        message = messages[index]
        found = [positions[i] for i in _input_ids(message) if i in positions]
        if found:
            new = ""
            for position in sorted(found, reverse=True):
                new = _model_at(models, position)
                if new:
                    break
            old = _model_before(models, min(found))
        elif order == len(requests) - 1:
            # The current prompt has no display row: it runs on the current
            # pilot. Each display prompt came before it.
            new = str(current_model or "").strip()
            old = _model_before(models, None)
        else:
            continue
        if new and old and new != old:
            notes[index] = note_text(old, new)
    return notes


def _with_note(content: Any, note: str) -> Any:
    if isinstance(content, list):
        kind = "text"
        for part in content:
            if isinstance(part, dict) and part.get("type") in ("text", "input_text"):
                kind = part["type"]
                break
        return [{"type": kind, "text": note}] + list(content)
    text = str(content or "")
    return note + "\n\n" + text if text else note


def apply_switch_notes(
    messages: List[dict],
    display: Sequence[Any],
    current_model: str = "",
) -> List[dict]:
    """A copy of *messages* with each switch note at the start of its prompt.

    The note goes into the prompt content and not into a separate row, so the
    user and assistant rows keep their order for each provider. The input
    rows are not changed. Best effort: a failure gives *messages* as is.
    """
    try:
        notes = switch_notes(messages, display, current_model)
    except Exception:
        return messages
    if not notes:
        return messages
    out = list(messages)
    for index, note in notes.items():
        row = dict(out[index])
        row["content"] = _with_note(row.get("content"), note)
        out[index] = row
    return out
