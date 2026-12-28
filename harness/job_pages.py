"""Page reads of the public Puppetmaster store, one page or a whole lane."""
from __future__ import annotations

import time
from dataclasses import replace

# Puppetmaster encodes the page again for each row, so many small pages cost
# less than a few large ones.
PAGE_BUDGET = dict(limit=50, max_scan=51, max_bytes=32768)
SNAPSHOT_RETRIES = 3
# A swarm has as many workers as its work needs, so the task lane has no limit.
# A long job can hold any number of records, so the artifact lane stops here
# and gives its cursor.
MAX_ARTIFACT_ROWS = 4000


def read_page(method, *args, **kwargs):
    """Live workers hold SQLite write locks for short bursts; the store reports that as
    ``read_snapshot_unavailable`` with a retry hint. Honor it a bounded number of times so a
    lock burst does not surface as an unavailable roster."""
    page = method(*args, **kwargs)
    for _ in range(SNAPSHOT_RETRIES - 1):
        if page.outcome != 'unavailable' or getattr(page, 'reason', None) != 'read_snapshot_unavailable':
            break
        time.sleep(min(max(getattr(page, 'retry_after_ms', None) or 100, 20), 250) / 1000)
        page = method(*args, **kwargs)
    return page


def read_lane(method, job_ref, *, most=None):
    """Follow the cursor to the end of a lane, or to ``most`` rows. All pages show the
    store at the revision of the first one. When a later page cannot be read, the result
    is partial and holds the rows up to there."""
    whole = read_page(method, job_ref, cursor=None, **PAGE_BUDGET)
    rows, scanned = list(whole.items), whole.scanned
    while whole.outcome == 'partial' and whole.next_cursor and (most is None or len(rows) < most):
        page = read_page(method, job_ref, cursor=whole.next_cursor, **PAGE_BUDGET)
        if page.outcome not in ('complete', 'partial') or page.revision != whole.revision:
            break
        rows.extend(page.items)
        scanned += page.scanned
        whole = page
    return replace(whole, items=tuple(rows), scanned=scanned)
