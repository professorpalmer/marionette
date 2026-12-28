"""Grounded synthesis for the LIVE query_wiki tool path.

The query_wiki handler in harness.conversation now folds the raw wiki result
through harness.nl_memory.answer_from_memory to surface a concise, cited answer
INSTEAD of a raw dump. The grounded step is fully guarded: any failure (bad
entries, model error, not-found sentinel) falls back to today's raw-dump path.

These tests are hermetic:
  * No network (conftest guards outbound sockets anyway).
  * No API keys -- the pilot's chat surface is monkeypatched to a fake.
  * Wiki is either not-configured (env cleared by conftest) or its .query is
    monkeypatched to return a fixed blob.

We drive the grounded step through the ConversationalSession._grounded_wiki_answer
helper the query_wiki handler calls, and assert on the string it hands back to
the handler. That is the same value the handler splices into the action-result
envelope, so failures here would show up as regressions in the live surface.
"""
import tempfile
import types


from harness.config import HarnessConfig
from harness.conversation import ConversationalSession


def _session():
    # A minimal, offline-friendly session. The stub-oracle driver never hits a
    # network, matching other conversation tests.
    cfg = HarnessConfig(driver="stub-oracle-v2", state_dir=tempfile.mkdtemp())
    return ConversationalSession(cfg)


class _FakeResp:
    """Duck-typed pilot response: has .text and .error, matching what the
    conversation layer already reads (see _make_summary / grounded closure)."""

    def __init__(self, text="", error=""):
        self.text = text
        self.error = error


class _FakePilot:
    """Records the last chat prompt and returns a scripted response.

    - `reply` is the string to return as resp.text.
    - `raises` is an Exception subclass/instance to raise from .chat().
    - `error` is a non-empty string to set on resp.error (the closure treats
      resp.error as a hard failure and falls back to raw).
    """

    def __init__(self, *, reply="", raises=None, error=""):
        self.reply = reply
        self.raises = raises
        self.error = error
        self.calls = []

    def chat(self, messages, system=None):
        self.calls.append({"messages": messages, "system": system})
        if self.raises is not None:
            raise self.raises
        return _FakeResp(text=self.reply, error=self.error)


# --------------------------- (a) grounded answer ----------------------------

def test_grounded_answer_with_citation_surfaces_over_raw():
    """When entries support an answer and the fake model cites [1], the
    surfaced text carries the grounded answer + a compact citations line."""
    session = _session()
    session.pilot = _FakePilot(reply="Default driver is the local adapter [1].")

    raw = (
        "Wiki search results:\n"
        "- Driver decision (driver-decision): We default to the local adapter for evals.\n"
        "- Auth notes (auth): JWT verified in middleware."
    )
    out = session._grounded_wiki_answer("what did we decide about the default driver?", raw)

    assert out, "grounded synthesis must return a non-empty string"
    assert "local adapter" in out
    assert "[1]" in out                     # citation marker preserved
    assert "Citations:" in out              # compact trailer
    assert "Driver decision" in out         # cited entry title surfaced



# ---------------------- (b) complete raises -> raw fallback -----------------


# ---------------------- (c) unconfigured wiki -> unchanged ------------------


def test_grounded_empty_on_empty_question_or_raw():
    session = _session()
    session.pilot = _FakePilot(reply="unused [1]")
    assert session._grounded_wiki_answer("", "some raw") == ""
    assert session._grounded_wiki_answer("q?", "") == ""


def test_grounded_never_raises_even_when_pilot_missing():
    """Belt-and-suspenders: if session.pilot is somehow None, we degrade to
    the raw path instead of exploding into the pilot loop."""
    session = _session()
    session.pilot = None
    out = session._grounded_wiki_answer("q", "Wiki search results:\n- t (s): b")
    assert out == ""


# ---------------- integration: handler splices grounded above raw -----------

def test_handler_envelope_carries_grounded_above_raw(monkeypatch):
    """The real query_wiki branch appends the grounded answer, then citations, then the raw result."""
    from harness.pilot import PilotAction
    from harness.send_loop_phases import dispatch_local_action

    session = _session()
    session.pilot = _FakePilot(reply="The default driver is local [1].")
    raw = "Wiki search results:\n- Driver decision (driver-decision): local adapter default."
    asked = []

    def query(question):
        asked.append(question)
        return raw

    monkeypatch.setattr(session, "_wiki", types.SimpleNamespace(configured=True, query=query))
    act = PilotAction(kind="query_wiki", arguments={"question": "default driver?"})

    events = list(dispatch_local_action(session, act, "w1", False, []))

    assert asked == ["default driver?"]
    assert [e.kind for e in events] == ["action_result"]
    surfaced = session._history[-1]["content"]
    assert surfaced.startswith("(query_wiki 'default driver?' returned)\n")
    answer_at = surfaced.index("The default driver is local [1].")
    cites_at = surfaced.index("Citations:")
    raw_at = surfaced.index("--- raw wiki result ---\n" + raw)
    assert answer_at < cites_at < raw_at
