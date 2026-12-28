"""Unit tests for validate_pilot_driver, _tier_of, and _AGENTIC_TEMPLATES."""
from harness.registry_wizard import validate_pilot_driver


def test_validate_pilot_driver_rejects_empty():
    got = validate_pilot_driver("")
    assert got["valid"] is False
    assert got["resolved_model_id"] is None
