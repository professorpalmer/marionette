"""Hybrid FTS: transcript + preview + artifact headline projections."""
from __future__ import annotations

import errno
import os
import sqlite3
import tempfile


from harness.api.sessions import SessionServices, get_sessions_search
from harness.session_fts import (
    best_effort_index_job_artifacts,
    index_session_artifacts,
    index_session_preview,
    index_session_transcript,
    search_sessions,
)
from types import SimpleNamespace


def _synthetic_transcript(
    user_text: str,
    *,
    assistant_text: str = "",
    display_artifacts: list | None = None,
) -> dict:
    history = [{"role": "user", "content": user_text}]
    display = [{"type": "message", "role": "user", "text": user_text}]
    if assistant_text:
        history.append({"role": "assistant", "content": assistant_text})
        display.append({"type": "message", "role": "assistant", "text": assistant_text})
    if display_artifacts:
        display.append(
            {
                "type": "card",
                "result": {"artifacts": display_artifacts},
            }
        )
    return {"history": history, "display": display, "job_ids": []}



def test_transcript_preview_artifact_all_discoverable():
    with tempfile.TemporaryDirectory() as state_dir:
        index_session_transcript(
            state_dir,
            "sess-all",
            _synthetic_transcript(
                "transcript-nebula-token",
                display_artifacts=[
                    {"type": "finding", "headline": "artifact-nebula-token headline"},
                ],
            ),
        )
        index_session_preview(state_dir, "sess-all", "preview-nebula-token")
        assert search_sessions(state_dir, "transcript-nebula")[0]["match_kind"] == "transcript"
        assert search_sessions(state_dir, "preview-nebula")[0]["match_kind"] == "preview"
        assert search_sessions(state_dir, "artifact-nebula")[0]["match_kind"] == "artifact"



def test_partial_migration_old_db_still_searches_transcripts():
    with tempfile.TemporaryDirectory() as state_dir:
        db_path = os.path.join(state_dir, "session_fts.sqlite")
        conn = sqlite3.connect(db_path)
        conn.execute(
            "CREATE VIRTUAL TABLE session_chunks USING fts5("
            "session_id UNINDEXED, chunk, tokenize = 'porter unicode61')"
        )
        conn.execute(
            "INSERT INTO session_chunks(session_id, chunk) VALUES (?, ?)",
            ("legacy-sess", "legacy-only pluto transcript token"),
        )
        conn.commit()
        conn.close()

        hits = search_sessions(state_dir, "pluto transcript")
        assert len(hits) == 1
        assert hits[0]["session_id"] == "legacy-sess"
        assert hits[0]["match_kind"] == "transcript"



def test_best_effort_hooks_never_raise(monkeypatch):
    with tempfile.TemporaryDirectory() as state_dir:
        def boom(*_a, **_k):
            raise RuntimeError("store unavailable")

        monkeypatch.setattr(
            "harness.session_fts.index_session_artifacts",
            boom,
        )

        def _connect_fail(_state_dir: str):
            raise OSError(errno.ENOSPC, "index unavailable")

        monkeypatch.setattr("harness.session_fts._connect", _connect_fail)
        assert best_effort_index_job_artifacts(state_dir, "job-1", session_id="sess-x") is False
        assert index_session_preview(state_dir, "", "text") is False
        assert index_session_preview(state_dir, "sess-x", "text") is False


def _session_services(state_dir: str) -> SessionServices:
    return SessionServices(
        sessions=SimpleNamespace(active="", list=lambda **_k: [{"id": "api-sess", "title": "Planets"}]),
        runners=SimpleNamespace(get=lambda _sid: None),
        cfg=SimpleNamespace(state_dir=state_dir, repo=state_dir),
        get_pilot=lambda: SimpleNamespace(load_history=lambda _h: None),
        sessions_state_dir=lambda: state_dir,
        save_active_transcript=lambda: None,
        attach_view=lambda *_a, **_k: None,
        sync_pilot_session_id=lambda: None,
        clear_active_pilot=lambda: None,
        diag=lambda *_a, **_k: None,
        is_app_install_root=lambda _p: False,
        ensure_home_workspace=lambda: state_dir,
        prepare_home_workspace=lambda: state_dir,
        home_workspace_path=lambda: state_dir,
        note_boot_repo=lambda _r: None,
        record_recent_workspace=lambda *_a, **_k: None,
        puppetmaster_available=lambda: False,
        index_codegraph_bg=lambda _r: None,
        maybe_refresh_codegraph=lambda _r: None,
        get_codegraph_status=lambda _r: "none",
        lease_exhausted_body=lambda _e: {},
        attach_view_transcript_payload=lambda _p, _s: {},
        parse_bool=lambda v: bool(v),
        set_codegraph_status=lambda *_a, **_k: None,
    )


def test_get_sessions_search_api_merges_sources():
    with tempfile.TemporaryDirectory() as state_dir:
        index_session_transcript(
            state_dir,
            "api-sess",
            _synthetic_transcript("api transcript mercury"),
        )
        code, payload = get_sessions_search({"q": ["mercury"]}, _session_services(state_dir))
        assert code == 200
        assert isinstance(payload, list)
        assert payload[0]["session_id"] == "api-sess"
        assert payload[0]["session"]["title"] == "Planets"
        # The index has no titles, so a renamed session comes from the session list.
        code, payload = get_sessions_search({"q": ["planets"]}, _session_services(state_dir))
        assert [(h["session_id"], h["snippet"], h["session"]["title"]) for h in payload] == [("api-sess", "", "Planets")]
        # Full-width letters match, as in the index search.
        code, payload = get_sessions_search({"q": ["ＰＬＡＮＥＴＳ"]}, _session_services(state_dir))
        assert [h["session_id"] for h in payload] == ["api-sess"]


def test_empty_job_artifact_rows_replaced_not_accumulated():
    with tempfile.TemporaryDirectory() as state_dir:
        index_session_artifacts(
            state_dir,
            "sess-empty-job",
            [{"id": "art-old", "headline": "stale pluto headline"}],
            job_id="",
        )
        index_session_artifacts(state_dir, "sess-empty-job", [], job_id="")
        hits = search_sessions(state_dir, "pluto")
        assert hits == []
        conn = sqlite3.connect(os.path.join(state_dir, "session_fts.sqlite"))
        try:
            rows = conn.execute(
                "SELECT artifact_id FROM artifact_headlines"
                " WHERE session_id = ? AND job_id = ''",
                ("sess-empty-job",),
            ).fetchall()
        finally:
            conn.close()
        assert rows == []


def test_secrets_redacted_from_indexed_transcript_and_search():
    secret = "sk-abcdefghijklmnopqrstuvwxyz1234567890"
    with tempfile.TemporaryDirectory() as state_dir:
        index_session_transcript(
            state_dir,
            "sess-secret",
            _synthetic_transcript(f"Use api_key={secret} in config"),
        )
        db_path = os.path.join(state_dir, "session_fts.sqlite")
        conn = sqlite3.connect(db_path)
        try:
            blob = conn.execute(
                "SELECT chunk FROM session_chunks WHERE session_id = ?",
                ("sess-secret",),
            ).fetchone()[0]
        finally:
            conn.close()
        assert secret not in blob
        assert "REDACTED" in blob
        assert search_sessions(state_dir, secret.split("-")[0]) == []
