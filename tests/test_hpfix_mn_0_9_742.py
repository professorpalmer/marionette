"""Smaller faults that the audit of v0.9.741 found in the code of v0.9.740."""
from __future__ import annotations

import types

import pytest

from harness import command_hints, command_jobs

KEY = "-----BEGIN PRIVATE KEY-----\n" + "QUJD\n" * 12000 + "-----END PRIVATE KEY-----\ndone\n"



def test_a_refused_path_is_not_a_missing_path():
    refused = command_hints.command_failure_hint("touch /etc/x", 1, "touch: cannot touch '/etc/x': Permission denied")
    missing = command_hints.command_failure_hint("ls x", 2, "ls: cannot access 'x': No such file or directory")
    assert "ownership" in refused and "does not exist" in missing



def test_long_output_of_a_job_keeps_source_code():
    text = "password = get_password()\nPASSWORD=hunter2x\n" + "x\n" * 200000
    shown, _ = command_jobs._bound_or_spill_output(types.SimpleNamespace(), "job", text)
    assert "password = get_password()" in shown and "hunter2x" not in shown




class _Reply:
    def __init__(self, body):
        self.body = body

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def read(self):
        return self.body


def test_a_refused_github_client_is_an_error(monkeypatch):
    from harness import git_provision

    reply = b'{"error": "incorrect_client_credentials", "error_description": "The client_id is not valid."}'
    monkeypatch.setattr(git_provision, "urlopen_once", lambda *a, **k: _Reply(reply))
    assert git_provision.GitProvisioner().device_flow_start("bad") == {"error": "The client_id is not valid."}
    monkeypatch.setattr(git_provision, "urlopen_once", lambda *a, **k: _Reply(b'{"device_code": "d", "user_code": "u"}'))
    assert git_provision.GitProvisioner().device_flow_start("good")["user_code"] == "u"


def test_the_model_check_asks_the_address_of_the_user_and_for_each_model(monkeypatch):
    from harness import registry_wizard
    from harness.providers import get_provider

    seen = []

    def answer(req, timeout=None):
        seen.append((req.full_url, {k.lower(): v for k, v in req.header_items()}))
        return _Reply(b'{"data": [{"id": "m"}]}')

    monkeypatch.setattr(registry_wizard, "urlopen_once", answer)
    monkeypatch.setenv("ZAI_BASE_URL", "https://zai.example/v4")
    assert registry_wizard.probe_provider(get_provider("zai"), "k")["source"] == "live"
    registry_wizard.probe_provider(get_provider("anthropic"), "sk-ant-api03-x")
    registry_wizard.probe_provider(get_provider("anthropic"), "sk-ant-oat01-x")
    assert seen[0][0] == "https://zai.example/v4/models"
    assert [url for url, _ in seen[1:]] == ["https://api.anthropic.com/v1/models?limit=100"] * 2
    assert seen[1][1]["x-api-key"] == "sk-ant-api03-x" and "x-api-key" not in seen[2][1]
    assert seen[2][1]["authorization"] == "Bearer sk-ant-oat01-x"



def test_a_comment_after_an_escaped_space_in_another_command():
    from harness.exec_report import is_check_command

    assert not is_check_command("a\\ b; x #c; pytest")
    assert is_check_command("((x=1<<2)); b\npytest\n2\nd")
    assert is_check_command("echo a\\>& pytest") and not is_check_command("echo a>& pytest")
    assert not is_check_command("echo " + "$(" * 5000 + "pytest")
    assert not is_check_command("cat <<'a\\b'\nx\npytest\na\\b\n")


@pytest.mark.parametrize("command,known", [
    ("FOO=$(case $X in a) echo 1;; (b|c) echo ')';; esac) pytest -q", True), ("FOO=$(echo a # )\n) pytest -q", True),
    ("FOO=$(cat <<EOF\n) pytest\nEOF\n) pytest -q", True), ("pytest -q 2> >(grep x | cat)", True),
    ("FOO=$(case x in a) case y in b) p;; esac;; c) p;; esac) pytest -q", True), ("FOO=1\u00a0pytest -q", False),
    ("FOO=$(time case x in a) :;; esac) pytest -q", True), ("x=$(case \"a;b\" in a) echo;; esac); pytest -q", True),
    ("x=$(case $(a|b) in a) echo;; esac); pytest -q", True), ("cat <<$'EO\\x46'\npytest\nEOF", False),
    ("x=$(echo case x in; ls) && pytest -q", True), ("x=$(if case a in a) :;; esac; then p; fi) pytest -q", True),
    ("FOO=$(case x \\\n in a) p;; esac) pytest -q", True), ("cat <<$'EO\\U00000046'\npytest\nEOF", False),
    ("$\"pytest\" -q", True), ("ls $(echo $(p)#x); pytest -q", True), ("ls &\\\n& pytest -q", True), ("(ls)#; pytest", False),
    ("((x=1<<2))\nb\n2\npytest", True), ("\"pyt\\\nest\" -q", True),
    ("x=$(f() { case x in a) :;; esac; }; f) pytest -q", True), ("cat <<$'\\cA'\npytest\n\x01", False),
    ("x=$(case x # c\n  # in\n in a) :;; esac) pytest -q", True), ("cat <<$'\\c?'\npytest\n\x7f", False),
    ("X=a\\\\ pytest -q", True), ("FOO=$( (case $X in a) (echo 1);; esac) ) pytest -q", True),
    ("FOO=\"$(echo case; echo \"in )\")\" pytest -q", True), ("diff <(pytest | sort) b", False),
    ("cat <<$'EOF'\npytest\nEOF", False), ("cat <<$\"EOF\"\npytest\nEOF", False), ("echo $(pytest; ls)", False),
])
def test_a_check_beside_a_substitution(command, known):
    from harness.exec_report import check_exit_known, is_check_command

    assert is_check_command(command) is known and check_exit_known(command) is known
