"""Faults of the local-model commands (mn743, round 2)."""
from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from harness.api.local_models import post_local_models
from harness.local_models import parse_command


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


@pytest.mark.parametrize("endpoint_id", ["", "box"])
def test_an_unknown_remove_target_is_refused(endpoint_id):
    status, payload, calls = _post({"type": "remove", "target": "bogus", "endpoint_id": endpoint_id})
    assert status == 400
    assert payload == {"error": "remove target must be model, runtime, or all"}
    assert calls == []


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


@pytest.mark.parametrize("value", ["Infinity", "-Infinity", "1e999"])
def test_an_infinite_context_length_is_refused(value):
    body = json.loads('{"type": "set_context", "endpoint_id": "box", "context_length": %s}' % value)
    status, payload, _calls = _post(body)
    assert status == 400
    assert payload == {"error": "set_context requires a positive context_length"}


def test_an_infinite_context_length_of_a_probe_is_unset():
    body = json.loads('{"type": "probe", "url": "http://127.0.0.1:1", "context_length": Infinity}')
    assert parse_command(body)["context_length"] is None


def test_a_sampling_number_too_large_for_a_float_is_refused():
    body = {"type": "set_sampling", "endpoint_id": "box", "model": "m",
            "sampling": {"temperature": 10 ** 400}}
    status, payload, _calls = _post(body)
    assert status == 400
    assert payload == {"error": "temperature is out of range"}


def test_a_whole_sampling_number_is_still_kept_as_a_float():
    command = parse_command({"type": "set_sampling", "endpoint_id": "box", "model": "m",
                             "sampling": {"temperature": 1}})
    assert isinstance(command["sampling"]["temperature"], float)
