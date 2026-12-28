"""Regression tests for the cp/mv/install/rsync rule of _detect_escaped_writes."""

from __future__ import annotations

import os

from harness.worker import _detect_escaped_writes

WT = "/tmp/hpfix_wt"


def _found(cmd: str) -> list[str]:
    events = [{"kind": "action_start", "data": {"kind": "run_command", "goal": cmd}}]
    return _detect_escaped_writes(events, WT)



def test_target_directory_option_is_destination():
    assert _found("cp -t /var/tmp/out a b") == [os.path.abspath("/var/tmp/out")]
    assert _found("cp -t out /etc/a /etc/b") == []



def test_cp_in_compound_shell_forms_still_escaped():
    cases = {
        "for f in a; do cp $f /var/tmp/z; done": "/var/tmp/z",
        "if x; then mv a /var/tmp/q; fi": "/var/tmp/q",
        "xargs -I{} cp {} /var/tmp/w": "/var/tmp/w",
        "nohup cp a /var/tmp/n": "/var/tmp/n",
        "time cp a /var/tmp/t": "/var/tmp/t",
        'bash -c "cp a /var/tmp/k"': "/var/tmp/k",
        "sh -c 'mv a /etc/x'": "/etc/x",
        "{ cp a /etc/y; }": "/etc/y",
    }
    for cmd, dest in cases.items():
        assert _found(cmd) == [os.path.abspath(dest)], cmd



# Bug 8c8070c4-5: install as an argument of a package manager only reads.
def test_package_manager_install_is_not_escaped():
    assert _found("pip install /tmp/pkg-1.0.whl") == []
    assert _found("npm install /tmp/pkg.tgz") == []
    assert _found("python -m pip install -U /tmp/pkg.whl") == []
    assert _found("sudo apt-get -y install /tmp/pkg.deb") == []
