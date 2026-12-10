"""``harness exec --api-key-env NAME`` reads the key from a variable that no
provider registry knows. The model's shell children got that variable, so a
``run_command`` could print the key that the run was given.
"""
from __future__ import annotations

from unittest import mock

import pytest

import harness.child_env as child_env
import harness.exec_cmd as ex
import harness.local_model_manager as lmm
import harness.task_container as tc
from harness.child_env import model_child_env


@pytest.fixture(autouse=True)
def _fresh_runtime_names():
    saved = set(child_env._RUNTIME_SECRET_NAMES)
    child_env._RUNTIME_SECRET_NAMES.clear()
    yield
    child_env._RUNTIME_SECRET_NAMES.clear()
    child_env._RUNTIME_SECRET_NAMES.update(saved)


class _Manager:
    def save_external(self, url, **kw):
        return {"externals": [{"id": "x", "selected_model": kw["model"]}]}


def test_endpoint_key_variable_does_not_reach_model_children(monkeypatch):
    monkeypatch.setenv("TASK_RELAY_KEY", "sk-task")
    with mock.patch.object(ex, "_pin_workers", lambda m: None), \
            mock.patch.object(lmm, "get_manager", lambda: _Manager()), \
            mock.patch.object(tc, "active", lambda: True):
        ex._endpoint_spec("http://127.0.0.1:9/v1", "m", "TASK_RELAY_KEY", None)
    assert "TASK_RELAY_KEY" not in model_child_env()


def test_gemini_key_variable_does_not_reach_model_children(monkeypatch):
    monkeypatch.setenv("TASK_GEMINI_KEY", "sk-gem")
    monkeypatch.delenv("HARNESS_GEMINI_BASE_URL", raising=False)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    with mock.patch.object(ex, "_pin_workers", lambda m: None):
        ex._gemini_spec("http://127.0.0.1:9", "gemini-x", "TASK_GEMINI_KEY")
    env = model_child_env()
    assert "TASK_GEMINI_KEY" not in env
    assert "GEMINI_API_KEY" not in env


def test_pass_list_still_wins(monkeypatch):
    child_env.register_secret_name("TASK_RELAY_KEY")
    monkeypatch.setenv("TASK_RELAY_KEY", "sk-task")
    monkeypatch.setenv("HARNESS_CHILD_ENV_PASS", "TASK_RELAY_KEY")
    assert model_child_env()["TASK_RELAY_KEY"] == "sk-task"
