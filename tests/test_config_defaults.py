"""Focused defaults for HarnessConfig driver / from_env layering.

The driver has no compiled-in default: an empty driver means no model is
picked yet. Hermetic: no network, no subprocess.
"""
from __future__ import annotations


from harness.config import HarnessConfig



def test_a_session_with_no_model_opens_and_asks_for_one(tmp_path):
    from harness.conversation import ConversationalSession
    s = ConversationalSession(HarnessConfig(state_dir=str(tmp_path), driver=""))
    reply = s.pilot.chat([{"role": "user", "content": "hi"}])
    assert reply.error == "No model is selected. Pick a model in the model menu."
