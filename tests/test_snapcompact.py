"""Hermetic snapcompact: archive + vault + journal on the existing path."""
from __future__ import annotations

from types import SimpleNamespace

from harness.api.session_control import (
    SessionControlServices,
    post_session_compact_routed,
    post_session_snapcompact,
)


NONCE = "omega-snap-token-9f3a"


def _messages():
    return [
        {"role": "user", "content": "Run the snapcompact probe."},
        {
            "role": "assistant",
            "content": f"Probe finished with measurement {NONCE}.",
        },
    ]



def _svc(tmp_path, pilot, sessions=None, not_ready=None):
    return SessionControlServices(
        cfg=SimpleNamespace(driver="m1", state_dir=str(tmp_path), max_context_tokens=96000),
        get_pilot=lambda: pilot,
        get_runners=lambda: SimpleNamespace(
            get=lambda sid: None,
            statuses=lambda: {},
            active_view_id="v1",
        ),
        gate_active_pilot_ready=lambda: not_ready,
        stash_put=lambda msg, imgs: "mid1",
        save_active_transcript=lambda: None,
        upload_dir="/uploads",
        diag=lambda *a: None,
        get_sessions=lambda: sessions or SimpleNamespace(active="sess-snap"),
        save_transcript=lambda *a, **k: None,
        set_resume_latch=lambda *a, **k: None,
        persist_boot_usage=lambda **k: None,
        peek_resume_pending=lambda idle, session_id="": False,
        consume_resume_pending=lambda idle, session_id="": False,
        checkpoint_transcript=lambda: None,
        context_at=lambda *a: None,
    )


class _SnapPilot:
    harness_session_id = "sess-snap"

    def export_transcript_data(self):
        return {"history": _messages(), "display": [], "job_ids": []}



def test_the_talk_of_the_open_session_never_goes_to_another_id(tmp_path):
    # The id decides on the encryption, so another id could write sealed words in plain text.
    svc = _svc(tmp_path, _SnapPilot())
    for call in (post_session_snapcompact(svc, {"session_id": "open-one"}),
                 post_session_compact_routed({"op": "snap", "session_id": "open-one"}, svc)):
        assert call[0] == 409 and call[1]["ok"] is False
    assert not [p for p in tmp_path.rglob("*") if p.is_file() and NONCE.encode() in p.read_bytes()]
    assert post_session_snapcompact(svc, {"session_id": "sess-snap"})[0] == 200
