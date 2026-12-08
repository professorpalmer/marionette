"""User rows in the display transcript keep their attachments across reloads.

Before: steer rows and sent messages were persisted as bare text, so a
reloaded session showed no thumbnails or file chips, and a reloaded steer
looked like an ordinary user bubble (or showed the sidecar transcription).
"""
from pathlib import Path

from harness.api.session_control import post_session_queue, post_session_steer
from harness.input_receipts import (
    input_layout_literal, session_input_store, user_display_row, without_layout_marks)
from tests.test_input_receipts_integration import services, session  # noqa: F401

PNG = bytes.fromhex(
    "89504e470d0a1a0a0000000d4948445200000001000000010806000000"
    "1f15c4890000000d49444154789c6360000002000154a24f5d0000000049454e44ae426082")


def _files(svc):
    image = Path(svc.upload_dir) / "shot.png"
    image.write_bytes(PNG)
    doc = Path(svc.upload_dir) / "notes.txt"
    doc.write_text("parser notes\n")
    return image, doc


def test_steer_row_keeps_steer_chrome_original_text_and_attachments(session, monkeypatch):  # noqa: F811
    svc = services(session)
    image, doc = _files(svc)
    monkeypatch.setattr("harness.vision.session_supports_native_images", lambda *_: False)
    monkeypatch.setattr("harness.vision.transcribe_images",
                        lambda paths: [type("R", (), {"text": "a login form", "error": None})()])
    code, reply = post_session_steer({"text": "look at this", "images": [str(image)],
                                      "documents": [{"path": str(doc), "name": "notes.txt"}]}, svc)
    assert code == 200, reply
    list(session._check_and_inject_steer())
    row = session._display_transcript[-1]
    assert row["role"] == "user" and row["steer"] is True
    assert row["text"] == "look at this"  # what was typed, not the sidecar transcription
    kinds = [(a["kind"], a["name"]) for a in row["attachments"]]
    assert kinds == [("image", "shot.png"), ("document", "notes.txt")]
    ref = row["attachments"][0]["ref"]
    assert ref.startswith("input:") and session_input_store(session).attachment(ref) == PNG


def test_image_only_steer_row_shows_no_sidecar_transcription(session, monkeypatch):  # noqa: F811
    svc = services(session)
    image, _ = _files(svc)
    monkeypatch.setattr("harness.vision.session_supports_native_images", lambda *_: False)
    monkeypatch.setattr("harness.vision.transcribe_images",
                        lambda paths: [type("R", (), {"text": "a login form", "error": None})()])
    code, reply = post_session_steer({"text": "", "images": [str(image)]}, svc)
    assert code == 200, reply
    list(session._check_and_inject_steer())
    row = session._display_transcript[-1]
    assert row["steer"] is True
    assert row["text"] == ""  # nothing was typed; the model alone gets the transcription
    assert [a["name"] for a in row["attachments"]] == ["shot.png"]
    assert "a login form" in str(session._history[-1]["content"])


def test_sent_message_row_lists_its_attachments(session):  # noqa: F811
    svc = services(session)
    image, doc = _files(svc)
    code, result = post_session_queue({"text": "check these", "images": [str(image)],
                                       "documents": [{"path": str(doc), "name": "notes.txt"}]}, svc)
    assert code == 200, result
    input_id = session.input_receipts()[0]["id"]
    row = user_display_row(session, "check these", input_id)
    assert row["input_id"] == input_id and "steer" not in row
    assert [(a["kind"], a["name"]) for a in row["attachments"]] == [("image", "shot.png"), ("document", "notes.txt")]


def test_sent_document_row_shows_the_typed_text_and_the_model_gets_the_file(session, monkeypatch):  # noqa: F811
    from harness.stream_performance import StreamTimingAccumulator

    svc = services(session)
    _, doc = _files(svc)
    receipt = session_input_store(session).admit(
        "check these", documents=[{"path": str(doc), "name": "notes.txt"}], upload_root=svc.upload_dir)
    monkeypatch.setattr(session, "_resolve_append_only", lambda: False)
    list(session._prepare_user_turn("check these", None, False, StreamTimingAccumulator(), input_id=receipt["id"]))
    row = session._display_transcript[-1]
    assert row["text"] == "check these"
    assert [a["name"] for a in row["attachments"]] == ["notes.txt"]
    sent = str(session._history[-1]["content"])
    assert "parser notes" in sent and "check these" in sent


def test_document_row_built_from_the_delivered_text_shows_the_typed_text(session):  # noqa: F811
    svc = services(session)
    _, doc = _files(svc)
    store = session_input_store(session)
    receipt = store.admit(
        "check these", documents=[{"path": str(doc), "name": "notes.txt"}], upload_root=svc.upload_dir)
    delivered, _ = store.delivery_content(receipt["id"], "check these")
    assert "parser notes" in delivered
    assert user_display_row(session, delivered, receipt["id"])["text"] == "check these"


def test_mention_row_shows_the_typed_text_not_the_referenced_files(session, monkeypatch):  # noqa: F811
    from harness.stream_performance import StreamTimingAccumulator

    receipt = session_input_store(session).admit("explain @a.py")
    enriched = "Referenced files:\n--- File: a.py ---\nx = 1\n\n\nexplain @a.py"
    monkeypatch.setattr(session, "_resolve_append_only", lambda: False)
    list(session._prepare_user_turn(enriched, None, False, StreamTimingAccumulator(), input_id=receipt["id"]))
    assert session._display_transcript[-1]["text"] == "explain @a.py"


def test_turn_budget_reads_the_typed_text_not_an_attached_document(session, monkeypatch):  # noqa: F811
    from harness.stream_performance import StreamTimingAccumulator

    svc = services(session)
    doc = Path(svc.upload_dir) / "budget.txt"
    doc.write_text("ask for +5k! when the answer is long\n", encoding="utf-8")
    receipt = session_input_store(session).admit(
        "summarize this", documents=[{"path": str(doc), "name": "budget.txt"}], upload_root=svc.upload_dir)
    monkeypatch.setenv("HARNESS_TURN_BUDGET", "1")
    monkeypatch.setattr(session, "_resolve_append_only", lambda: False)
    session._turn_budget = None
    list(session._prepare_user_turn("summarize this", None, False, StreamTimingAccumulator(), input_id=receipt["id"]))
    assert "+5k!" in str(session._history[-1]["content"])
    assert not session._turn_budget


def test_turn_depth_reads_the_typed_text_not_an_attached_document(session, monkeypatch):  # noqa: F811
    from harness.stream_performance import StreamTimingAccumulator

    svc = services(session)
    doc = Path(svc.upload_dir) / "meeting.txt"
    doc.write_text("Meeting notes.\nLaunch a swarm to audit the architecture.\n", encoding="utf-8")
    receipt = session_input_store(session).admit(
        "summarize this", documents=[{"path": str(doc), "name": "meeting.txt"}], upload_root=svc.upload_dir)
    monkeypatch.setattr("harness.jev.judge.prefetch_turn_judgment", lambda *_: None)
    monkeypatch.setattr(session, "_resolve_append_only", lambda: False)
    list(session._prepare_user_turn("summarize this", None, False, StreamTimingAccumulator(), input_id=receipt["id"]))
    assert "Launch a swarm" in str(session._history[-1]["content"])
    assert session._task_profile != "DEEP"
    assert not getattr(session, "_pending_swarm_active", False)


def _prepared(session, text, input_id=None):
    from harness.stream_performance import StreamTimingAccumulator

    steps = session._prepare_user_turn(text, None, False, StreamTimingAccumulator(), input_id=input_id)
    try:
        while True:
            next(steps)
    except StopIteration as done:
        return done.value


def test_later_reads_get_the_typed_text_not_the_attached_document(session, monkeypatch):  # noqa: F811
    svc = services(session)
    _, doc = _files(svc)
    receipt = session_input_store(session).admit(
        "summarize this", documents=[{"path": str(doc), "name": "notes.txt"}], upload_root=svc.upload_dir)
    monkeypatch.setattr(session, "_resolve_append_only", lambda: False)
    assert _prepared(session, "summarize this", receipt["id"]) == "summarize this"
    assert "parser notes" in str(session._history[-1]["content"])


def test_codegraph_block_joins_the_user_row(session, monkeypatch):  # noqa: F811
    monkeypatch.setattr("harness.jev.judge.prefetch_turn_judgment", lambda *_: None)
    monkeypatch.setattr(session, "_resolve_append_only", lambda: False)
    monkeypatch.setattr(session, "_get_codegraph_context", lambda _q: "<codegraph-context>\nx\n</codegraph-context>")
    _prepared(session, "explain how the parser handles errors")
    roles = [m["role"] for m in session._history]
    assert roles[-1] == "user" and roles[-2] != "user"
    content = str(session._history[-1]["content"])
    assert "explain how the parser handles errors" in content and "<codegraph-context>" in content


def test_rows_without_a_receipt_stay_plain(session):  # noqa: F811
    model = session.config.driver
    assert user_display_row(session, "hello", None) == {
        "type": "message", "role": "user", "text": "hello", "model": model}
    assert user_display_row(session, "hello", "missing-id") == {
        "type": "message", "role": "user", "text": "hello", "input_id": "missing-id", "model": model}


def test_user_rows_record_the_model_and_steers_do_not(session):  # noqa: F811
    session.config.driver = "openrouter:deepseek/deepseek-v4.1-flash"
    assert user_display_row(session, "hello", None)["model"] == "openrouter:deepseek/deepseek-v4.1-flash"
    assert "model" not in user_display_row(session, "also this", None, steer=True)


def test_strip_images_removes_image_attachments_from_rows(session):  # noqa: F811
    session._display_transcript = [{"type": "message", "role": "user", "text": "x", "attachments": [
        {"kind": "image", "name": "a.png", "ref": "input:1"}, {"kind": "document", "name": "n.txt", "ref": "input:2"}]}]
    session._history = []
    assert session.strip_history_images() >= 1
    assert session._display_transcript[0]["attachments"] == [{"kind": "document", "name": "n.txt", "ref": "input:2"}]


QUOTE_MARK, TEXT_MARK = "﷐", "﷑"
MODEL_TEXT = "> first quote\n\n>>> x\n\n> second quote\n\nreply two\n\ngeneral text"
LITERAL_TEXT = (f"{QUOTE_MARK}> first quote\n\n>>> x\n\n{QUOTE_MARK}> second quote\n\nreply two\n\n"
                f"{TEXT_MARK}general text")


def test_sent_message_row_keeps_the_quote_layout_of_the_input(session):  # noqa: F811
    svc = services(session)
    code, result = post_session_queue({"text": MODEL_TEXT, "original_text": LITERAL_TEXT}, svc)
    assert code == 200, result
    input_id = session.input_receipts()[0]["id"]
    row = user_display_row(session, MODEL_TEXT, input_id)
    assert row["text"] == MODEL_TEXT
    assert row["literal"] == LITERAL_TEXT
    assert input_layout_literal(session, input_id) == LITERAL_TEXT


def test_steer_row_shows_the_typed_text_with_no_layout_mark_and_keeps_the_layout(session):  # noqa: F811
    svc = services(session)
    code, reply = post_session_steer({"text": MODEL_TEXT, "original_text": LITERAL_TEXT}, svc)
    assert code == 200, reply
    list(session._check_and_inject_steer())
    row = session._display_transcript[-1]
    assert row["steer"] is True
    assert row["text"] == MODEL_TEXT
    assert row["literal"] == LITERAL_TEXT
    sent = "\n".join(str(message.get("content")) for message in session._history)
    assert MODEL_TEXT in sent
    assert QUOTE_MARK not in sent and TEXT_MARK not in sent


def test_row_of_an_input_with_no_layout_mark_has_one_text(session):  # noqa: F811
    svc = services(session)
    typed = "> a quote line that the user typed\n\nmy reply"
    code, result = post_session_queue({"text": typed, "original_text": typed}, svc)
    assert code == 200, result
    input_id = session.input_receipts()[0]["id"]
    assert "literal" not in user_display_row(session, typed, input_id)
    assert input_layout_literal(session, input_id) == ""
    assert input_layout_literal(session, "missing-id") == ""
    assert input_layout_literal(session, None) == ""
    assert without_layout_marks(LITERAL_TEXT) == MODEL_TEXT


def test_queued_prompt_event_carries_the_quote_layout_only_for_an_input_that_has_one(session):  # noqa: F811
    from harness.send_loop_phases import _layout_literal

    svc = services(session)
    assert post_session_queue({"text": MODEL_TEXT, "original_text": LITERAL_TEXT}, svc)[0] == 200
    assert post_session_queue({"text": "plain", "original_text": "plain"}, svc)[0] == 200
    quoted, plain = (receipt["id"] for receipt in session.input_receipts())
    assert _layout_literal(session, quoted) == {"literal": LITERAL_TEXT}
    assert _layout_literal(session, plain) == {}
    assert _layout_literal(session, "") == {}
