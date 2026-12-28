"""Harness E2E: the product Session drives real Puppetmaster offline via the
stub driver. Proves the loop end to end with zero keys before any GUI."""
import tempfile

import pytest

from test_offline_demo_seam import offline_demo  # noqa: F401

from harness.config import HarnessConfig
from harness.session import Session

pytestmark = pytest.mark.usefixtures("offline_demo")


def _stub_session():
    cfg = HarnessConfig(driver="stub-oracle-v2", reach="openrouter",
                        budget=3, worker_mode="inline",
                        state_dir=tempfile.mkdtemp(prefix="harness-t-"))
    return Session(cfg)



def test_durable_state_reads_back_jobs():
    s = _stub_session()
    res = s.run_collect("Audit this repository for the single biggest risk.")
    assert res.terminal_action in ("stop", "answer")
    st = s.state()
    jobs = st.list_jobs()
    assert len(jobs) >= 1
    # artifacts readable for the GUI
    arts = st.job_artifacts(jobs[0]["id"])
    assert isinstance(arts, list)
