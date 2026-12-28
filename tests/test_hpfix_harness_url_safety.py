from __future__ import annotations

from harness.url_safety import _check_ip, _embedded_ipv4s, _ip_is_metadata, is_safe_url_pinned


def test_scoped_metadata_ipv6_is_blocked_with_private_urls_on():
    ok, reason = _check_ip("fd00:ec2::254%eth0", True)
    assert not ok
    assert "metadata" in reason
