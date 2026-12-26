"""A message that the agent did not read yet is never lost, and the user can send it now."""
from __future__ import annotations

import base64

import pytest

from harness.api.session_control import (
    get_session_queue,
    post_session_interrupt,
    post_session_queue,
    post_session_steer,
)
from test_input_receipts_integration import services, session  # noqa: F401 (fixture)

PNG = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg==")


def queue(session):
    return get_session_queue(session.harness_session_id, services(session))[1]


def texts(rows):
    return [row["text"] for row in rows]


def steer(session, text, **extra):
    code, reply = post_session_steer({"text": text, **extra}, services(session))
    assert code == 200 and reply["ok"], reply
    return reply["input_id"]


@pytest.fixture
def busy(session):  # noqa: F811
    assert session._busy.acquire(blocking=False)
    session._mark_busy_acquired()
    return session


def test_a_stop_keeps_each_waiting_message(busy):
    picture = services(busy).upload_dir + "/room.png"
    open(picture, "wb").write(PNG)
    first = steer(busy, "wrong room", images=[picture])
    steer(busy, "go back up")
    post_session_queue({"text": "then save"}, services(busy))
    assert texts(queue(busy)["steers"]) == ["wrong room", "go back up"]

    code, reply = post_session_interrupt({}, busy.harness_session_id, services(busy))
    assert code == 200 and "notices" not in reply
    after = queue(busy)
    assert after["steers"] == [] and after["items"] == []
    assert texts(after["held_items"]) == ["wrong room", "go back up", "then save"]
    assert after["held_items"][0]["input_id"] == first and len(after["held_items"][0]["images"]) == 1
    # Nothing speaks about a drop, now or in the next turn, and nothing runs by itself.
    assert busy._display_transcript == [] and list(busy._flush_stop_boundary_notices()) == []
    assert busy.handoff_prompt() == {}


def test_a_held_message_can_go_or_leave(busy):
    ids = [steer(busy, text) for text in ("one", "two", "three")]
    busy.interrupt()
    busy._busy.release()
    svc = services(busy)
    code, reply = post_session_queue({"send_now": ids[1]}, svc)
    assert code == 200 and reply["interrupted"] is False and reply["item"]["text"] == "two"
    assert post_session_queue({"id": ids[0]}, svc)[1]["ok"] is True
    left = queue(busy)
    assert (texts(left["items"]), texts(left["held_items"])) == (["two"], ["three"])
    assert busy.handoff_prompt(ids[1])["text"] == "two"
    # A turn took it. A second press sends nothing.
    assert post_session_queue({"send_now": ids[1]}, svc)[0] == 409


def test_send_now_ends_the_turn_and_keeps_the_others(busy):
    first = steer(busy, "one")
    second = steer(busy, "two")
    post_session_queue({"text": "three"}, services(busy))
    code, reply = post_session_queue({"send_now": second}, services(busy))
    assert code == 200 and reply["interrupted"] is True and reply["status"] == "accepted"
    assert busy._cancel.is_set()
    after = queue(busy)
    assert texts(after["items"]) == ["two", "one", "three"]
    assert after["steers"] == [] and after["held_items"] == []
    assert busy.handoff_prompt()["id"] == second
    assert busy.handoff_prompt()["id"] == first


def test_send_now_does_not_stop_the_turn_for_a_message_that_was_read(busy):
    read = steer(busy, "one")
    row, = [e.data for e in busy._check_and_inject_steer() if e.kind == "steer"]
    assert (row["input_id"], row["text"], row["steer"]) == (read, "one", True)
    code, reply = post_session_queue({"send_now": read}, services(busy))
    assert code == 409 and reply["code"] == "input_sent"
    assert not busy._cancel.is_set()


def test_a_waiting_message_can_be_taken_back(busy):
    first = steer(busy, "one")
    steer(busy, "two")
    svc = services(busy)
    assert post_session_queue({"id": first}, svc)[1]["ok"] is True
    assert texts(queue(busy)["steers"]) == ["two"]
    assert post_session_queue({"clear": True}, svc)[1]["cleared"] == 1
    assert queue(busy)["steers"] == [] and list(busy._check_and_inject_steer()) == []


def test_a_steer_that_meets_a_stop_at_its_boundary_is_held(busy):
    steer(busy, "one")
    actions = busy._drain_steer_actions()
    busy.interrupt()
    assert busy._publish_input_actions(actions, ["one"]) is False
    assert texts(queue(busy)["held_items"]) == ["one"]
    assert busy._display_transcript == []
