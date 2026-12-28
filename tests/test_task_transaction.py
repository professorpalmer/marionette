"""Hermetic tests for lightweight task transactions."""
from __future__ import annotations


from harness.task_transaction import (
    new_transaction,
)



def test_new_transaction_never_raises_on_none():
    tx = new_transaction(None)  # type: ignore[arg-type]
    assert tx.goal == ""
    assert tx.phase == "intake"
