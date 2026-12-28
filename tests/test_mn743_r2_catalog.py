"""Faults of the local-model commands (mn743, round 2)."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from harness.api.local_models import post_local_models


class _Manager:
    def __init__(self):
        self.calls = []

    def remove(self, target, endpoint_id=""):
        self.calls.append((target, endpoint_id))
        return {}


def _post(body):
    manager = _Manager()
    status, payload = post_local_models(body, SimpleNamespace(manager=manager))
    return status, payload, manager.calls



@pytest.mark.parametrize("body, call", [
    ({}, ("all", "")),
    ({"target": "model"}, ("model", "")),
    ({"target": "runtime"}, ("runtime", "")),
    ({"target": "all", "endpoint_id": "box"}, ("all", "box")),
    ({"endpoint_id": "box"}, ("all", "box")),
])
def test_a_known_remove_target_still_works(body, call):
    status, _payload, calls = _post({"type": "remove", **body})
    assert (status, calls) == (200, [call])
