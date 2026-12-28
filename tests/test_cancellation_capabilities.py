"""Compatibility refusal and exact native selection at the public boundary."""
from types import SimpleNamespace

from harness.api import jobs



def test_local_incarnation_required_and_checked_at_effect_boundary(tmp_path):
    import threading
    from harness.local_jobs import LocalJobsMixin
    pilot = LocalJobsMixin()
    pilot.harness_session_id = 'A'
    pilot.config = SimpleNamespace(repo=str(tmp_path), driver='stub')
    pilot._local_jobs = {}
    pilot._local_job_cancels = {}
    pilot._local_jobs_lock = threading.Lock()
    pilot._local_jobs_path = str(tmp_path / 'jobs.json')
    pilot._load_local_jobs()
    pilot._register_local_job('local-one', 'work', skip_routing_preview=True)
    svc = jobs.make_job_services(cfg=pilot.config, sessions=SimpleNamespace(active='A'),
                                get_pilot=lambda: pilot)
    selection = dict(version=1, source='local', session_id='A', repo=str(tmp_path),
                     job_ref=dict(job_id='local-one', state_id=None))
    assert jobs.post_swarm_cancel({'selection': selection}, svc)[0] == 409
    selection['local_incarnation'] = 'stale'
    assert jobs.post_swarm_cancel({'selection': selection}, svc)[0] == 409
    assert not pilot._local_job_cancels['local-one'].is_set()
    selection['local_incarnation'] = pilot.local_metadata_handle().incarnation
    original = pilot.cancel_local_job
    def replaced(jid, *, incarnation):
        pilot._local_metadata.incarnation = 'replacement'
        return original(jid, incarnation=incarnation)
    pilot.cancel_local_job = replaced
    assert jobs.post_swarm_cancel({'selection': selection}, svc)[0] == 409
    assert not pilot._local_job_cancels['local-one'].is_set()
    pilot.cancel_local_job = original
    selection['local_incarnation'] = 'replacement'
    assert jobs.post_swarm_cancel({'selection': selection}, svc)[0] == 200
    assert pilot._local_job_cancels['local-one'].is_set()
