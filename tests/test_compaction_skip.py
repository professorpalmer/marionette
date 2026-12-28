from __future__ import annotations


from harness.compaction_mixin import (
    REASON_BELOW_TRIGGER,
    REASON_CACHE_DEFERRED,
    REASON_OK,
    REASON_RESIDUAL_OFF,
    REASON_THRASH_COOLDOWN,
    SKIP_BELOW_THRESHOLD,
    SKIP_DEFERRED_PLUGIN,
    SKIP_DISABLED,
    compaction_skip_reason,
)


def test_skip_taxonomy_maps_dest_reasons():
    assert compaction_skip_reason(REASON_RESIDUAL_OFF) == SKIP_DISABLED
    assert compaction_skip_reason(REASON_BELOW_TRIGGER) == SKIP_BELOW_THRESHOLD
    assert compaction_skip_reason(REASON_CACHE_DEFERRED) == SKIP_DEFERRED_PLUGIN
    assert compaction_skip_reason(REASON_THRASH_COOLDOWN) == SKIP_DEFERRED_PLUGIN
    assert compaction_skip_reason(REASON_OK) is None
