"""Records, review round 1: key shapes, the doctor exit code and a version 1 secret store."""
from __future__ import annotations

import json

import pytest

SECRET = "pypi-secret-value-123456"


@pytest.mark.parametrize("key", ["AIza" + "a" * 35, "AIza" + "b-_4567" * 5, "AKIA" + "A" * 16])
@pytest.mark.parametrize("after", ["_old", "-old", "_", "-", " end", ""])
def test_vendor_key_before_a_joiner_is_masked(key, after):
    from harness.api.redaction import redact_key_shapes, redact_secret_text

    assert redact_key_shapes(f"x {key}{after}") == f"x REDACTED{after}"
    assert key not in redact_secret_text(f"x {key}{after}")


def test_longer_word_is_no_vendor_key():
    from harness.api.redaction import redact_key_shapes

    text = "AIza" + "a" * 36
    assert redact_key_shapes(text) == text


@pytest.mark.parametrize("broken, code", [(True, 1), (False, 0)])
def test_doctor_bundle_keeps_the_exit_code(tmp_path, monkeypatch, capsys, broken, code):
    from harness import diag_bundle, providers
    from harness.doctor import run_doctor

    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("HARNESS_STATE_DIR", str(tmp_path))
    monkeypatch.setenv("HARNESS_DRIVER", "stub-oracle-v2")
    monkeypatch.delenv("HARNESS_WIKI_URL", raising=False)
    monkeypatch.setattr(diag_bundle, "write_diag_bundle", lambda *a, **k: ("bundle.zip", {}))
    if broken:
        def fail(*args, **kwargs):
            raise RuntimeError("broken")

        monkeypatch.setattr(providers, "build_doctor_driver", fail)
    assert run_doctor(["--bundle", str(tmp_path / "out")]) == code
    out = capsys.readouterr().out
    assert "diagnostics bundle: bundle.zip" in out
    assert ("one or more hard failures" in out) is broken


def test_secret_of_a_store_that_cannot_be_rewritten_is_masked(tmp_path, monkeypatch):
    from harness import secret_vault

    monkeypatch.setenv("HARNESS_STATE_DIR", str(tmp_path))
    monkeypatch.setenv("PYPI_TOKEN", SECRET)
    monkeypatch.setattr(secret_vault, "_VALUES", {})
    store = tmp_path / "secret-vault.json"
    store.write_text(json.dumps(
        {"v": 1, "agents": {"default": {"pypi": {"token": {"n": "00", "c": "ab"}}}}}), encoding="utf-8")
    key = tmp_path / "secret-vault.key"
    key.write_bytes(b"k" * 32)

    def read_only(*args, **kwargs):
        raise PermissionError("read-only folder")

    with monkeypatch.context() as patch:
        patch.setattr(secret_vault.tempfile, "mkstemp", read_only)
        assert secret_vault.mask_secret_values(f"log {SECRET} end") == "log REDACTED end"
        assert secret_vault.presence("default", "pypi", "token")["present"] is True
        # A save that fails still says so.
        with pytest.raises(PermissionError):
            secret_vault.put_secret("default", "pypi", "token", "another-value-1", environ={})
        assert key.read_bytes() == b"k" * 32
    # The folder can be written again: the values and the key go.
    secret_vault.presence("default")
    assert json.loads(store.read_text(encoding="utf-8"))["v"] == 2
    assert not key.exists()
