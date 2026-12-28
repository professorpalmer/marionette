"""Bounded cancellation views and strict public PM contract boundaries."""
from importlib import import_module
from inspect import signature


def runtime_available(store=None):
    """No store discovery or body reads when the pinned PM lacks exact controls."""
    try:
        contracts = import_module('puppetmaster.contracts')
        identity = import_module('puppetmaster.identity')
        if not hasattr(identity, 'StoreIdentityError'):
            return False
        if not {'version', 'incarnation'} <= signature(contracts.JobRef).parameters.keys():
            return False
        if not {'task_id', 'generation', 'lease_id', 'owner'} <= signature(contracts.TaskBinding).parameters.keys():
            return False
    except (ImportError, AttributeError, TypeError, ValueError):
        return False
    return store is None or all(callable(getattr(store, name, None)) for name in (
        'list_job_summaries', 'list_task_refs', 'get_task_by_id',
        'get_cancellation_receipt', 'request_cancellation'))


def parse_job_ref(value):
    from puppetmaster.contracts import JobRef
    if (not isinstance(value, dict) or not {'job_id', 'state_id'} <= value.keys()
            or value.keys() - {'job_id', 'state_id', 'version', 'incarnation'}):
        raise ValueError('invalid job reference')
    return JobRef(**value)


def parse_bindings(value):
    from puppetmaster.contracts import TaskBinding
    if not isinstance(value, list) or not value:
        raise ValueError('provide at least one task binding')
    bindings = []
    for item in value:
        if not isinstance(item, dict) or set(item) != {'task_id', 'generation', 'lease_id', 'owner'}:
            raise ValueError('invalid task binding')
        if any(v is not None and (not isinstance(v, str) or not v or len(v) > 256)
               for v in (item['lease_id'], item['owner'])):
            raise ValueError('invalid lease identity')
        if not isinstance(item['task_id'], str) or not 1 <= len(item['task_id']) <= 256:
            raise ValueError('invalid task identity')
        bindings.append(TaskBinding(**item))
    if len({b.task_id for b in bindings}) != len(bindings):
        raise ValueError('duplicate task binding')
    return tuple(sorted(bindings, key=lambda b: b.task_id))


def task_page(store, ref):
    from ..job_pages import read_lane

    return read_lane(store.list_task_refs, ref)


def follow_workers(store):
    """A worker that started or ended since the view was read stays selected."""
    return {'follow': True} if 'follow' in signature(store.request_cancellation).parameters else {}
