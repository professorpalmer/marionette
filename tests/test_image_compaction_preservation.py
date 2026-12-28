"""Exact native image retention with real journal, archive and cold restore."""
import base64
import copy

import pytest

from harness.compaction_archive import load_compaction_archive_page
from harness.context_budget import serialized_history_bytes
from harness.sessions import load_transcript
from test_turn_compaction_ownership import fat_session

PNG = base64.b64decode('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+jRZkAAAAASUVORK5CYII=')


def image_row(label):
    return {'role': 'user', 'content': [
        {'type': 'text', 'text': label},
        {'type': 'image_url', 'image_url': {'url': 'data:image/png;base64,' + base64.b64encode(PNG).decode()}}],
        'opaque': {'signature': label}}


def setup_session(tmp_path, monkeypatch):
    s = fat_session(tmp_path, monkeypatch)
    monkeypatch.setenv('HARNESS_COMPACTION_RESIDUAL', 'catalog')
    s._history.insert(3, image_row('old'))
    s._history.append(image_row('latest'))
    return s


def originals(s):
    rows, _ = load_compaction_archive_page(s.state_dir, 'default', limit=400)
    found = list(rows)
    for row in rows:
        found.extend(row.get('_image_aging_projection', {}).get('rows', []))
    return found


@pytest.mark.parametrize('emergency', [False, True])
def test_success_retains_exact_images(tmp_path, monkeypatch, emergency):
    s = setup_session(tmp_path, monkeypatch)
    before = copy.deepcopy(s._history)
    events = list(s._maybe_compact_history(force=True, emergency=emergency))
    assert not events[-1].data.get('aborted'), events[-1].data
    assert image_row('old') in originals(s)
    assert image_row('latest') in s._history
    assert serialized_history_bytes(s._history) < serialized_history_bytes(before)
    assert load_transcript(s.state_dir, 'default')['history'] == s._history[1:]



@pytest.mark.parametrize('emergency, boundary', [
    (True, 'archive_before'), (True, 'archive_after'), (True, 'transcript_before'), (True, 'transcript_after'),
    (False, 'transcript_before'),
])
def test_failure_boundaries_never_lose_only_originals(tmp_path, monkeypatch, emergency, boundary):
    from harness import compaction_archive as ca, sessions
    s = setup_session(tmp_path, monkeypatch)
    before = copy.deepcopy(s._history)
    if boundary.startswith('archive'):
        real = ca.append_compaction_archive
        def fail(*args, **kwargs):
            if boundary.endswith('after'): real(*args, **kwargs)
            raise OSError('injected archive failure')
        monkeypatch.setattr(ca, 'append_compaction_archive', fail)
    else:
        real = sessions._write_transcript
        count = 0
        def fail(*args, **kwargs):
            nonlocal count
            count += 1
            if count > 1: return real(*args, **kwargs)
            if boundary.endswith('after'): real(*args, **kwargs)
            raise OSError('injected transcript failure')
        monkeypatch.setattr(sessions, '_write_transcript', fail)
    list(s._maybe_compact_history(force=True, emergency=emergency))
    cold = load_transcript(s.state_dir, 'default')
    assert image_row('old') in originals(s) + s._history
    assert image_row('old') in originals(s) + cold['history']
    if boundary != 'transcript_after': assert s._history == before
