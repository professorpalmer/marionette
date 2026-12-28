"""GET /api/diagnostics authenticated route."""

from __future__ import annotations

from harness.api.doctor import DoctorServices, get_diagnostics

DEEPSEEK_V4_FLASH_VISION_EXP = "openrouter:deepseek/deepseek-v4-flash-vision-exp"



def test_get_diagnostics_surfaces_hard_failures(monkeypatch):
    """Catalog-unknown slugs are not hard fails; a broken store still is."""
    def explode(*_args, **_kwargs):
        raise RuntimeError("store down")

    monkeypatch.setattr("puppetmaster.store_factory.create_store", explode)
    svc = DoctorServices(
        get_driver=lambda: "stub-oracle",
        get_reach=lambda: "local",
        get_repo=lambda: "",
    )
    with __import__("harness.correlation", fromlist=["correlation_scope"]).correlation_scope("diag-fail"):
        status, payload = get_diagnostics(svc)
    assert status == 200
    assert payload["diagnostic"] is not None
    assert payload["diagnostic"]["scope"] == "backend"
    assert payload["diagnostic"]["recovery"] == {"kind": "retry", "label": "Retry"}
    assert payload["diagnostic"]["correlation_id"] == "diag-fail"



def _compat(base_url: str, **kwargs):
    from pmharness.drivers.openai_compat import OpenAICompatDriver

    return OpenAICompatDriver("local:e/m", "m", base_url, "LOCAL_E_API_KEY", **kwargs)



def test_doctor_does_not_demand_a_key_from_a_keyless_local_endpoint(monkeypatch):
    # A loopback llama.cpp / LM Studio server needs no key; the false
    # "API key not set" warning became a backend diagnostic that replaced
    # panel content across the app.
    monkeypatch.delenv("LOCAL_E_API_KEY", raising=False)
    monkeypatch.setattr("harness.providers.build_doctor_driver", lambda spec, reach="": _compat("http://127.0.0.1:8080/v1"))
    svc = DoctorServices(get_driver=lambda: "local:e/m", get_reach=lambda: "", get_repo=lambda: "")
    status, payload = get_diagnostics(svc)
    row = next(c for c in payload["checks"] if c["name"] == "driver local:e/m")
    assert row["status"] == "ok"
    assert "no key required" in row["detail"]

    monkeypatch.setattr("harness.providers.build_doctor_driver", lambda spec, reach="": _compat("https://api.example.com/v1"))
    status, payload = get_diagnostics(svc)
    row = next(c for c in payload["checks"] if c["name"] == "driver local:e/m")
    assert row["status"] == "warn"
