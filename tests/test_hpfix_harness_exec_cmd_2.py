"""Regression tests for the /api root check in the endpoint URL that harness exec saves."""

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
        ex._endpoint_spec(url, "m", "", None)
    return seen["base"]


def test_apiary_root_gets_v1():
    assert normalize_endpoint_url("http://h/apiary") == "http://h/apiary/v1"


def test_endpoint_spec_saves_apiary_with_v1():
    assert _saved_base("http://h:8000/apiary/") == "http://h:8000/apiary/v1"


def test_api_prefixed_segment_gets_v1():
    assert normalize_endpoint_url("http://h/api-gw/x") == "http://h/api-gw/x/v1"


def test_ollama_api_root_kept():
    assert normalize_endpoint_url("http://localhost:11434/api") == "http://127.0.0.1:11434/api"


def test_endpoint_spec_keeps_api_segment():
    assert _saved_base("http://h:8000/proxy/api/") == "http://h:8000/proxy/api"
