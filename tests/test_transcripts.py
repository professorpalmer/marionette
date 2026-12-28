
from harness.conversation import ConversationalSession
from harness.config import HarnessConfig
from harness.sessions import save_transcript, load_transcript



def test_export_load_history_roundtrip_preserves_assistant_phase():
    """Issue #228: known Responses phase survives transcript export/reload."""
    cfg = HarnessConfig()
    session = ConversationalSession(cfg)
    turns = [
        {"role": "user", "content": "inspect the sql"},
        {
            "role": "assistant",
            "content": "I'll inspect the SQL first.",
            "phase": "commentary",
        },
        {
            "role": "assistant",
            "content": "The employee filter explains it.",
            "phase": "final_answer",
        },
        {"role": "assistant", "content": "legacy answer"},
    ]
    session._history.extend(turns)
    exported = session.export_history()
    assert exported[1]["phase"] == "commentary"
    assert exported[2]["phase"] == "final_answer"
    assert "phase" not in exported[3]

    session2 = ConversationalSession(cfg)
    session2.load_history(exported)
    assert session2._history[2]["phase"] == "commentary"
    assert session2._history[3]["phase"] == "final_answer"
    assert "phase" not in session2._history[4]



def test_save_load_transcript_to_disk(tmp_path):
    state_dir = str(tmp_path)
    session_id = "test-session-123"
    messages = [
        {"role": "user", "content": "ping"},
        {"role": "assistant", "content": "pong"}
    ]
    
    save_transcript(state_dir, session_id, messages)
    
    p = tmp_path / "transcripts" / f"{session_id}.json"
    assert p.exists()
    
    loaded = load_transcript(state_dir, session_id)
    assert loaded == messages


def test_save_load_transcript_corrupt_or_missing(tmp_path):
    state_dir = str(tmp_path)
    
    # Missing file
    loaded_missing = load_transcript(state_dir, "non-existent")
    assert loaded_missing == []
    
    # Corrupt file
    session_id = "corrupt-session"
    trans_dir = tmp_path / "transcripts"
    trans_dir.mkdir(parents=True, exist_ok=True)
    p = trans_dir / f"{session_id}.json"
    p.write_text("{this is corrupt json: [}")
    
    loaded_corrupt = load_transcript(state_dir, session_id)
    assert loaded_corrupt == []
