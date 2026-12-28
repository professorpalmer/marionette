"""Session-scoped compaction archive sidecar."""
from __future__ import annotations

import json

from harness.api.sessions import remove_session_transcript
from harness.compaction_archive import (
    ARCHIVE_TRUNCATION_FLAG,
    append_compaction_archive,
    compaction_archive_path,
    load_compaction_archive_messages,
    remove_compaction_archive,
)
from harness.sessions import save_transcript



def test_session_isolation_and_traversal(tmp_path):
    state_dir = str(tmp_path)
    append_compaction_archive(state_dir, "alpha", [{"role": "user", "content": "secret-a"}])
    append_compaction_archive(state_dir, "beta", [{"role": "user", "content": "secret-b"}])
    assert [m.get("content") for m in load_compaction_archive_messages(state_dir, "alpha")] == [
        "secret-a"
    ]
    assert [m.get("content") for m in load_compaction_archive_messages(state_dir, "beta")] == [
        "secret-b"
    ]
    # Same sanitizer as save_transcript: "../alpha" collapses to "alpha".
    assert [m.get("content") for m in load_compaction_archive_messages(state_dir, "../alpha")] == [
        "secret-a"
    ]
    assert append_compaction_archive(state_dir, "../etc/passwd", [{"role": "user", "content": "x"}])
    from pathlib import Path

    trans = Path(state_dir) / "transcripts"
    written = list(trans.glob("*.archive.json"))
    assert written
    for path in written:
        assert path.parent == trans
        assert ".." not in path.name
    assert not (Path(state_dir) / "etc").exists()


def test_remove_session_transcript_clears_archive(tmp_path):
    state_dir = str(tmp_path)
    sid = "sess_clear"
    append_compaction_archive(state_dir, sid, [{"role": "user", "content": "gone"}])
    save_transcript(state_dir, sid, {"history": [], "display": [], "job_ids": []})
    archive = compaction_archive_path(state_dir, sid)
    from pathlib import Path

    assert Path(archive).is_file()
    remove_session_transcript(sid, state_dir=state_dir)
    assert not Path(archive).exists()
    assert load_compaction_archive_messages(state_dir, sid) == []
    remove_compaction_archive(state_dir, sid)  # idempotent



def test_byte_cap_bounds_sidecar_and_signals_truncation(tmp_path, monkeypatch):
    import harness.compaction_archive as archive_mod

    monkeypatch.setattr(archive_mod, "ARCHIVE_MAX_MESSAGES", 400)
    monkeypatch.setattr(archive_mod, "ARCHIVE_MAX_SERIALIZED_BYTES", 800)
    monkeypatch.setattr(archive_mod, "ARCHIVE_LOAD_MAX_BYTES", 8 * 1024)
    state_dir = str(tmp_path)
    sid = "sess_byte_cap"
    incoming = [{"role": "user", "content": f"blob-{i}-" + ("x" * 120)} for i in range(20)]
    assert append_compaction_archive(state_dir, sid, incoming)
    loaded = load_compaction_archive_messages(state_dir, sid)
    assert any(m.get(ARCHIVE_TRUNCATION_FLAG) for m in loaded)
    serialized = json.dumps(loaded, default=str).encode("utf-8")
    assert len(serialized) <= 800
    assert len(loaded) < 20
    from pathlib import Path

    path = Path(compaction_archive_path(state_dir, sid))
    assert path.stat().st_size <= 8 * 1024
    contents = [m.get("content") for m in loaded if not m.get(ARCHIVE_TRUNCATION_FLAG)]
    assert contents[0].startswith("blob-0-")
    assert contents[-1].startswith("blob-19-")
