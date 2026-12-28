from __future__ import annotations

import logging
from types import SimpleNamespace

import pytest

from harness import diag


@pytest.fixture(autouse=True)
def _isolated_logger(tmp_path, monkeypatch):
    logger = logging.Logger("pmharness.diag")
    private_logging = SimpleNamespace(**vars(logging))
    private_logging.getLogger = lambda _name: logger
    monkeypatch.setattr(diag, "logging", private_logging)
    monkeypatch.setattr(diag, "_logger", None)
    monkeypatch.setenv("HARNESS_STATE_DIR", str(tmp_path))
    yield
    for handler in list(logger.handlers):
        handler.close()
        logger.removeHandler(handler)


def _flush(logger: logging.Logger) -> None:
    for handler in logger.handlers:
        handler.flush()



def test_oversized_existing_log_rolls_on_first_emit(tmp_path, monkeypatch):
    monkeypatch.setattr(diag, "_MAX_BYTES", 128, raising=False)
    monkeypatch.setattr(diag, "_BACKUP_COUNT", 3, raising=False)
    path = tmp_path / "diagnostics.log"
    path.write_text("old-log\n" * 40, encoding="utf-8")

    diag.note("oversized", msg="new-entry")
    _flush(diag._get_logger())

    assert "old-log" in (tmp_path / "diagnostics.log.1").read_text(encoding="utf-8")
    assert "oversized: new-entry" in path.read_text(encoding="utf-8")
