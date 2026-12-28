"""Bounded durable generations, using actual archive files and product paging."""
import json
from pathlib import Path

import pytest

from harness import compaction_archive as archive
from harness.sessions import load_transcript


def test_complete_append_chunks_middle_over_message_cap(tmp_path):
    """One Compact of 400+ rows must archive every row, not abort."""
    state = str(tmp_path)
    rows = [{"role": "user", "content": f"fat-{i}"} for i in range(archive.ARCHIVE_MAX_MESSAGES + 50)]
    assert archive.append_compaction_archive(
        state, "fat", rows, require_complete=True, commit_id="fat-one",
    )
    page, total = archive.load_compaction_archive_page(state, "fat", offset=0, limit=3)
    assert total == len(rows)
    assert page == rows[:3]
    last, last_total = archive.load_compaction_archive_page(
        state, "fat", offset=len(rows) - 2, limit=2,
    )
    assert last_total == len(rows)
    assert last == rows[-2:]



def test_complete_append_archives_an_image_row_over_the_byte_cap_without_pixels(tmp_path):
    """A 16 MB screenshot row made every Compact abort archive_failed (session 56a91c059ed3)."""
    state = str(tmp_path)
    pixels = "data:image/png;base64," + "A" * (archive.ARCHIVE_MAX_SERIALIZED_BYTES + 100)
    rows = [
        {"role": "user", "content": [
            {"type": "text", "text": "look at this"},
            {"type": "image_url", "image_url": {"url": pixels}},
        ]},
        {"role": "assistant", "content": "seen"},
    ]
    assert archive.append_compaction_archive(
        state, "shot", rows, require_complete=True, commit_id="shot-one",
    )
    page, total = archive.load_compaction_archive_page(state, "shot", offset=0, limit=2)
    assert total == 2
    assert page[0]["content"][0] == {"type": "text", "text": "look at this"}
    assert page[0]["content"][1]["type"] == "text"
    assert "image" in page[0]["content"][1]["text"]
    assert page[1] == rows[1]



def test_legacy_migration_preserves_rows_and_role_offsets(tmp_path):
    state = str(tmp_path)
    original = [{'role': 'user', 'content': f'legacy-{i}'} for i in range(400)]
    assert archive.append_compaction_archive(state, 's', original)
    assert archive.append_compaction_archive(state, 's', [{'role': 'assistant', 'content': 'new'}],
                                             require_complete=True, commit_id='new')
    assert archive.load_compaction_archive_page(state, 's', offset=399) == (original[399:] + [{'role': 'assistant', 'content': 'new'}], 401)
    assert archive.load_compaction_archive_page(state, 's', role='assistant') == ([{'role': 'assistant', 'content': 'new'}], 1)



@pytest.mark.parametrize('boundary', ['segment_published', 'manifest_published'])
def test_abrupt_exit_during_segment_publication(tmp_path, boundary):
    import subprocess
    import sys
    script = '''
import os, sys
from pathlib import Path
from harness import compaction_archive as archive
from harness.history_compaction_journal import commit_compacted_transcript
state, boundary = sys.argv[1:]
replace = os.replace
def crash(src, dst):
    replace(src, dst)
    if (boundary == 'segment_published' and Path(dst).parent.name.endswith('.segments')) or (boundary == 'manifest_published' and str(dst).endswith('.archive.json')):
        os._exit(73)
os.replace = crash
commit_compacted_transcript(state, 's', {'history': [{'role':'user','content':'unsaved-exact'}]}, {'history': []}, [{'role':'user','content':'unsaved-exact'}])
'''
    result = subprocess.run([sys.executable, '-c', script, str(tmp_path), boundary], timeout=30)
    assert result.returncode == 73
    assert load_transcript(str(tmp_path), 's')['history'] == [{'role': 'user', 'content': 'unsaved-exact'}]
    assert archive.load_compaction_archive_page(str(tmp_path), 's') == ([], 0)
    assert load_transcript(str(tmp_path), 's')['history'][0]['content'] == 'unsaved-exact'


@pytest.mark.parametrize('damage', ['missing', 'older'])
def test_pending_generation_republishes_missing_manifest(tmp_path, damage):
    import subprocess
    import sys
    from bench.compaction_durable import SID
    result = subprocess.run([sys.executable, '-m', 'bench.compaction_durable', '--child', 'crash',
                             '--state', str(tmp_path), '--boundary', 'after_transcript_replace'], timeout=30)
    assert result.returncode == 71
    manifest = Path(archive.compaction_archive_path(str(tmp_path), SID))
    if damage == 'missing':
        manifest.unlink()
    else:
        manifest.write_text(json.dumps({'version': 2, 'session_id': SID, 'head': '', 'total': 0, 'commit_id': ''}))
    assert any(row.get('_compressed_summary') for row in load_transcript(str(tmp_path), SID)['history'])
    assert archive.load_compaction_archive_page(str(tmp_path), SID)[1] == 18



def test_a_message_of_the_live_chat_does_not_read_the_archive(tmp_path, monkeypatch):
    from harness.input_receipts import InputReceiptStore

    old = [{"role": "user", "content": str(n), "input_id": f"old-{n}"} for n in range(900)]
    assert archive.append_compaction_archive(str(tmp_path), "s", old, require_complete=True)
    store = InputReceiptStore(str(tmp_path), "s")
    path = store.path.with_name("s.json")
    path.write_text(json.dumps({"history": [{"role": "user", "content": "x", "input_ids": ["new"]}]}), encoding="utf-8")
    assert store._durable_ids({"new", "old-3", "old-899", "none"}) == {"new", "old-3", "old-899"}
    reads = []
    real = archive._archive_batches
    monkeypatch.setattr(archive, "_archive_batches", lambda *a, **k: reads.append(1) or real(*a, **k))
    assert store._durable_ids({"new"}) == {"new"} and not reads
    assert store._durable_ids({"old-3"}) == {"old-3"} and reads == [1]
