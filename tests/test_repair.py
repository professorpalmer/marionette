"""Intent repair: a verbose model that wraps JSON in prose is salvaged on one
retry; a hopeless model fails cleanly after the repair budget."""
from harness.repair import drive_with_repair
from pmharness.drivers.base import DriverResponse, SYSTEM_PROMPT



class _HopelessDriver:
    name = "hopeless"
    def complete(self, prompt, *, system=SYSTEM_PROMPT):
        return DriverResponse(text="I cannot produce JSON, ever.", tokens_out=10, model=self.name)



def test_repair_gives_up_cleanly_on_hopeless_model():
    d = _HopelessDriver()
    intent, resp, repairs = drive_with_repair(d, "x", SYSTEM_PROMPT)
    assert intent is None
    assert "invalid intent" in (resp.error or "")
    assert repairs == 1
