"""Regression tests for the endpoint URL that harness exec saves."""

from unittest import mock

import harness.exec_cmd as ex
import harness.local_model_manager as lmm
import harness.task_container as tc
from harness.local_models import normalize_endpoint_url


def _saved_base(url):
    seen = {}

    class Manager:
        def save_external(self, url, **kw):
            seen["base"] = normalize_endpoint_url(url)
            return {"externals": [{"id": "x", "selected_model": kw["model"]}]}

    with mock.patch.object(ex, "_pin_workers", lambda m: None), \
            mock.patch.object(lmm, "get_manager", lambda: Manager()), \
            mock.patch.object(tc, "active", lambda: True):
        spec = ex._endpoint_spec(url, "m", "", None)
    return spec, seen["base"]


def test_ipv6_endpoint_keeps_brackets():
    spec, base = _saved_base("http://[fd00::1]:8000")
    assert base == "http://[fd00::1]:8000/v1"
    assert spec == "local:x/m"


def test_ipv6_endpoint_without_port_keeps_brackets():
    assert normalize_endpoint_url("http://[fd00::1]/v1") == "http://[fd00::1]/v1"


def test_ipv4_endpoint_unchanged():
    _, base = _saved_base("http://10.0.0.5:8000")
    assert base == "http://10.0.0.5:8000/v1"


def test_ipv6_loopback_still_maps_to_ipv4():
    assert normalize_endpoint_url("http://[::1]:8000") == "http://127.0.0.1:8000/v1"
