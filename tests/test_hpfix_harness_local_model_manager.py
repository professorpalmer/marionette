from __future__ import annotations

from harness.local_model_manager import LocalModelManager
from tests.test_local_model_manager import _tiny_catalog


def _manager(tmp_path):
    catalog, _, _ = _tiny_catalog(tmp_path)

    def transport(url, **kwargs):
        return {
            "payload": {"data": [{"id": "kimi"}, {"id": "glm"}]},
            "headers": {},
            "status": 200,
        }

    return LocalModelManager(
        root=str(tmp_path / "lm"),
        catalog=catalog,
        probe_transport=transport,
    )


def test_resave_external_keeps_sampling_overrides(tmp_path):
    mgr = _manager(tmp_path)
    snap = mgr.save_external("http://127.0.0.1:8080/v1", model="kimi")
    eid = snap["externals"][0]["id"]
    configured = {"temperature": 0.6, "top_p": 0.95}
    mgr.set_external_sampling(eid, "kimi", configured)
    snap = mgr.save_external("http://127.0.0.1:8080/v1", model="glm", name="renamed")
    record = snap["externals"][0]
    assert record["sampling"] == {"kimi": configured}
    assert record["selected_model"] == "glm"
    assert record["name"] == "renamed"
    assert mgr.resolve_spec(f"local:{eid}/kimi")["sampling"] == configured


def test_first_save_external_has_no_sampling(tmp_path):
    mgr = _manager(tmp_path)
    snap = mgr.save_external("http://127.0.0.1:8080/v1", model="kimi")
    assert len(snap["externals"]) == 1
    assert not snap["externals"][0].get("sampling")
