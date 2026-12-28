from __future__ import annotations

import json
import pytest


SECRET = "pypi-secret-value-123456"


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
