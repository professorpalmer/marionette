"""Marionette-owned Chrome reaper: match own profiles, never live Chrome."""
from __future__ import annotations

from harness.browser_reap import (
    parse_posix_ps,
    parse_wmic_list,
    reap_targets,
)

CHROME = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
MAC = {"home": "/Users/t", "platform": "darwin"}



def test_reap_targets_own_and_orphaned_never_siblings_live_browsers():
    rows = parse_posix_ps("\n".join([
        "  11  1 " + CHROME + " --user-data-dir=/Users/t/Library/Application Support/Google/Chrome",
        "  22  1 " + CHROME + " --user-data-dir=/Users/t/.pmharness/browser-profile --no-first-run",
        "  33  1 " + CHROME + " --user-data-dir=/Users/t/.pse-harness/home/.pmharness/browser-profile --x",
        "  40  1 /Applications/Marionette.app/Contents/MacOS/Marionette",
        "  41 40 python -m harness.cli gui --port 5",
        "  42 41 " + CHROME + " --headless=new --user-data-dir=/var/folders/x/T/pm-cdp-sib --no-first-run",
        "  50  1 python -m harness.cli gui --port 6",
        "  51 50 " + CHROME + " --headless=new --user-data-dir=/var/folders/x/T/pm-cdp-mine --no-first-run",
        "  61  1 " + CHROME + " --headless=new --user-data-dir=/var/folders/x/T/pm-cdp-orphan --x",
        "  71 999 " + CHROME + " --headless=new --user-data-dir=/var/folders/x/T/pm-cdp-gone --x",
    ]))
    assert reap_targets(rows, self_pid=50, **MAC) == [22, 51, 61, 71]


def test_parse_wmic_list_reads_parent_ids():
    text = "\r\n".join([
        'CommandLine=chrome.exe --user-data-dir="C:\\Users\\t\\.pmharness\\browser-profile"',
        "ParentProcessId=4",
        "ProcessId=22",
        "",
        "junk",
        "ProcessId=0",
    ])
    assert parse_wmic_list(text) == [
        (22, 4, 'chrome.exe --user-data-dir="C:\\Users\\t\\.pmharness\\browser-profile"'),
    ]
