"""The per-session _busy lock must self-heal: if a previous turn's stream was
abandoned without releasing it (hard crash / unclosed generator), a leaked lock
would otherwise wedge the pilot forever ("stopped doing anything")."""
import time
import tempfile

from harness.config import HarnessConfig
from harness.conversation import ConversationalSession


def _session():
    cfg = HarnessConfig(driver="stub-oracle-v2", state_dir=tempfile.mkdtemp())
    return ConversationalSession(cfg)



def test_reaped_turn_release_cannot_steal_a_later_turns_lock(monkeypatch):
    """Generation guard: after turn A is reaped and turn B takes the lock, A's own
    finally (_release_busy) must be a no-op so it cannot free B's lock and break
    the single-writer invariant."""
    monkeypatch.setenv("HARNESS_TURN_DEADLINE_SECONDS", "1")
    s = _session()

    # Turn A acquires and is then wedged + reaped.
    s._busy.acquire(blocking=False)
    gen_a = s._mark_busy_acquired()
    s._busy_since = time.monotonic() - 100.0
    s._busy_last_progress = s._busy_since
    s._state = "thinking"
    assert s._reap_stuck_turn() is True

    # Turn B legitimately takes the freed lock.
    assert s._busy.acquire(blocking=False) is True
    gen_b = s._mark_busy_acquired()
    assert gen_b != gen_a

    # Turn A's delayed finally must NOT release B's lock.
    s._release_busy(gen_a)
    assert s._busy.acquire(blocking=False) is False  # B still holds it

    # B's own release works normally.
    s._release_busy(gen_b)
    assert s._busy.acquire(blocking=False) is True
    s._busy.release()


def test_interrupt_recovers_lock_even_when_executing():
    # The "stop a chat right as it runs tool calls" case: the interrupted turn is
    # blocked in a subprocess so it never released _busy AND _state is still
    # 'executing' (not idle). Without the interrupt flag the normal stale-recovery
    # (which requires _state == 'idle') would NOT fire and the next message would
    # wrongly error 'session busy'. An explicit interrupt() must let the next turn
    # recover after a short grace.
    s = _session()
    s._busy.acquire(blocking=False)
    s._busy_since = time.monotonic() - 1.0  # held 1s, past the 0.5s interrupt grace
    s._state = "executing"  # still mid-tool, NOT idle
    s.interrupt()           # user hit Stop

    events = list(s.send("next message"))
    busy = [e for e in events if e.kind == "error" and "busy" in str(e.data.get("error", ""))]
    assert not busy, f"interrupt should have recovered the lock: {busy}"



def test_send_stale_recovers_even_if_on_interrupt_raises(monkeypatch):
    """on_interrupt failures must not leave the send-stale path wedged."""
    monkeypatch.setenv("HARNESS_SEND_STALE_SECONDS", "2")
    monkeypatch.setenv("HARNESS_TURN_DEADLINE_SECONDS", "600")
    s = _session()
    s._busy.acquire(blocking=False)
    s._mark_busy_acquired()
    s._busy_since = time.monotonic() - 5.0
    s._busy_last_progress = s._busy_since
    s._state = "thinking"

    class BoomPilot:
        def on_interrupt(self):
            raise RuntimeError("interrupt hook exploded")

    s.pilot = BoomPilot()
    events = list(s.send("hello after boom interrupt"))
    busy = [e for e in events if e.kind == "error" and "busy" in str(e.data.get("error", ""))]
    assert not busy, f"on_interrupt raise left session busy: {busy}"


def test_send_stale_window_uses_the_local_budget_for_local_pilots(monkeypatch):
    """A long local prefill (no progress for 5 min) is inside the 15 min local
    window; send() must not interrupt it on the 3 min cloud clock."""
    monkeypatch.delenv("HARNESS_SEND_STALE_SECONDS", raising=False)
    monkeypatch.setenv("HARNESS_TURN_DEADLINE_SECONDS", "3600")
    s = _session()
    s.config.driver = "local:managed/qwen-test"
    interrupted = []
    monkeypatch.setattr(s.pilot, "on_interrupt", lambda: interrupted.append(1), raising=False)
    s._busy.acquire(blocking=False)
    s._mark_busy_acquired()
    s._busy_since = time.monotonic() - 300.0
    s._busy_last_progress = s._busy_since
    s._state = "thinking"

    events = list(s.send("follow-up during prefill"))
    busy = [e for e in events if e.kind == "error" and "busy" in str(e.data.get("error", ""))]
    assert busy, "a healthy local turn was force-released at the cloud window"
    assert interrupted == []


def test_reap_uses_inactivity_not_lock_age(monkeypatch):
    session = _session()
    monkeypatch.setenv("HARNESS_TURN_DEADLINE_SECONDS", "10")
    assert session._busy.acquire(blocking=False)
    generation = session._mark_busy_acquired()
    session._busy_since = time.monotonic() - 600
    session._busy_last_progress = time.monotonic()

    assert session._reap_stuck_turn() is False
    assert session._busy.locked()
    session._release_busy(generation)


def test_stale_generation_cannot_refresh_new_owner_progress():
    session = _session()
    assert session._busy.acquire(blocking=False)
    old_generation = session._mark_busy_acquired()
    session._release_busy(old_generation)
    assert session._busy.acquire(blocking=False)
    new_generation = session._mark_busy_acquired()
    before = session._busy_last_progress

    assert session._note_busy_progress(old_generation) is False
    assert session._busy_last_progress == before
    assert session._note_busy_progress(new_generation) is True
    session._release_busy(new_generation)


def test_a_long_command_is_not_a_stuck_turn(monkeypatch):
    """A quiet command of 11 minutes ended a healthy turn, and the app blamed the provider."""
    from harness.conversation import ConvEvent

    monkeypatch.delenv("HARNESS_TURN_DEADLINE_SECONDS", raising=False)
    session = _session()
    reaped = []

    def silent_for(seconds):
        session._busy_since = session._busy_last_progress = time.monotonic() - seconds
        reaped.append(session._reap_stuck_turn())

    def turn(*_args, **_kwargs):
        yield ConvEvent("action_start", {"id": "a1", "kind": "run_command", "goal": "make"})
        silent_for(3600)  # The longest time of a command.
        # A message that comes now does not end the turn either.
        assert list(session.send("hi"))[0].data["error"].startswith("session busy")
        silent_for(3600 + 700)  # A step that never comes back does not hold the chat for ever.
        yield ConvEvent("action_result", {"id": "a1", "status": "ok"})

    monkeypatch.setattr(session, "_send_locked", turn)
    events = list(session.send("go"))
    assert reaped == [False, True]
    assert events[-1].kind == "error" and events[-1].data["code"] == "turn_stuck"
    row = session._display_transcript[-1]
    assert (row["type"], row["data"]["error"]) == ("turn_terminal", events[-1].data["error"])

    # With no step, the same silence is the model.
    def waits_for_the_model(*_args, **_kwargs):
        yield ConvEvent("action_start", {"id": "a1", "kind": "run_command", "goal": "make"})
        yield ConvEvent("action_result", {"id": "a1", "status": "ok"})
        silent_for(700)

    reaped.clear()
    monkeypatch.setattr(session, "_send_locked", waits_for_the_model)
    list(session.send("go"))
    assert reaped == [True]
