"""Characterization tests for cost/usage helper peel into harness.api.cost."""
from __future__ import annotations


import harness.api.cost as cost
import harness.server as server



def test_sum_job_set_savings_aggregates(monkeypatch):
    # Patch on server: _sum_job_set_savings late-binds through harness.server
    # so historical monkeypatches keep working after the peel.
    monkeypatch.setattr(server, "_routing_saved_usd", lambda arts: 1.5)
    monkeypatch.setattr(server, "_cache_saved_usd_swarm", lambda arts, reg: 0.25)
    routing, cache = cost._sum_job_set_savings(
        ["a", "b"], lambda jid: [], registry=[]
    )
    assert routing == 3.0
    assert cache == 0.5
