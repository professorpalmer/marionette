"""Disposable schedule workflow regressions; no providers or live jobs."""
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

import pytest

from harness.api import schedules as api
from harness.schedule_core import Schedule, CronExpr, due_fire_at, next_real_fire_after, validate_timezone
from harness.schedule_store import ScheduleStore
from harness.scheduler import resolve_schedule_repo


@pytest.fixture
def state(tmp_path, monkeypatch):
    monkeypatch.setenv('HARNESS_STATE_DIR', str(tmp_path))
    return tmp_path


def spec(state, **kwargs):
    return dict(name='Daily', objective='Inspect', cron='30 9 * * *', repo=str(state), **kwargs)


def test_iana_gap_fold_and_month_jump():
    zone = ZoneInfo('America/New_York')
    assert validate_timezone(' America/New_York ') == 'America/New_York'
    cron = CronExpr.parse('30 2 * * *')
    assert next_real_fire_after(cron, datetime(2026, 3, 8, 1, 59, tzinfo=zone)) == datetime(2026, 3, 9, 2, 30, tzinfo=zone)
    s = Schedule(id='x', name='x', objective='x', cron='30 1 * * *', timezone=zone.key)
    first = due_fire_at(s, datetime(2026, 11, 1, 5, 30, tzinfo=timezone.utc))
    assert first.timestamp() == datetime(2026, 11, 1, 5, 30, tzinfo=timezone.utc).timestamp()
    s.last_fire_at = first.timestamp()
    assert due_fire_at(s, datetime(2026, 11, 1, 6, 30, tzinfo=timezone.utc)) is None
    nxt = next_real_fire_after(CronExpr.parse('0 9 1 1 *'), datetime(2026, 9, 1, tzinfo=zone))
    assert nxt == datetime(2027, 1, 1, 9, tzinfo=zone)


def test_create_edit_timezone_revision_and_pause(state):
    code, added = api.post_schedules_add(spec(state, timezone='Asia/Kolkata'))
    assert code == 200
    assert added['timezone'] == 'Asia/Kolkata'
    assert added['next_fires'][0].endswith('+05:30')
    code, edited = api.post_schedules_update(dict(id=added['id'], revision=added['revision'], timezone='UTC'))
    assert code == 200
    assert edited['revision'] > added['revision']
    code, error = api.post_schedules_update(dict(id=added['id'], revision=added['revision'], name='Stale'))
    assert code == 409
    assert 'reload' in error['error'].lower()
    code, paused = api.post_schedules_disable(dict(id=added['id'], revision=edited['revision']))
    assert code == 200 and not paused['enabled']
    assert paused['next_fires'] == []


@pytest.mark.parametrize('patch', [dict(max_seconds='oops'), dict(max_tokens=-1), dict(max_swarms=1.5), dict(enabled='false'), dict(timezone='Fake/Zone'), dict(cron='0 0 30 2 *'), dict(objective=' '), dict(repo='relative')])
def test_invalid_create_is_actionable_and_atomic(state, patch):
    code, body = api.post_schedules_add({**spec(state), **patch})
    assert code == 400
    assert body['error']
    assert api.get_schedules()[1]['schedules'] == []


@pytest.mark.parametrize('repo', [
    pytest.param('', id='unscoped'),
    pytest.param('relative', id='relative_legacy_scope'),
])
def test_unscoped_schedule_does_not_follow_environment(monkeypatch, repo):
    monkeypatch.setenv('HARNESS_REPO', '/some/other/project')
    assert resolve_schedule_repo(Schedule(id='x', name='x', objective='x', cron='* * * * *', repo=repo)) == ''


def test_run_now_overlap_is_conflict_without_execution(state, monkeypatch):
    code, added = api.post_schedules_add(spec(state))
    store = ScheduleStore(str(state / 'schedules.sqlite'))
    store.try_claim(added['id'], 1, 'daemon')
    store.close()
    import harness.scheduler as scheduler
    monkeypatch.setattr(scheduler, '_default_session_factory', lambda _: pytest.fail('overlap executed'))
    code, result = api.post_schedules_run_now(dict(id=added['id']))
    assert code == 409
    assert result['ok'] is False
    assert result['run']['status'] == 'blocked'



def test_stale_writer_cannot_pause_or_execute_updated_row(state):
    path = str(state / 'schedules.sqlite')
    first, second = ScheduleStore(path), ScheduleStore(path)
    try:
        original = first.add(Schedule(id='', name='x', objective='x', cron='* * * * *'))
        updated = second.update_fields(original.id, expected_revision=original.revision, objective='New objective')
        assert first.try_claim(original.id, 1, 'old-daemon', expected_revision=original.revision) is None
        from harness.schedule_store import ScheduleConflict
        with pytest.raises(ScheduleConflict, match='reload'):
            first.set_enabled(original.id, False, expected_revision=original.revision)
        assert second.get(original.id).enabled
        assert not second.get(original.id).cancel_requested
        assert second.get(original.id).objective == 'New objective'
        assert updated.revision == original.revision + 1
    finally:
        first.close()
        second.close()



def test_create_retry_is_idempotent_and_key_reuse_cannot_overwrite(state):
    import uuid
    body = spec(state, request_id=str(uuid.uuid4()))
    first = api.post_schedules_add(body)
    retry = api.post_schedules_add(body)
    assert first[0] == retry[0] == 200
    assert first[1]['id'] == retry[1]['id']
    assert len(api.get_schedules()[1]['schedules']) == 1
    code, error = api.post_schedules_add({**body, 'objective': 'Different objective'})
    assert code == 409
    assert 'already' in error['error'].lower()
