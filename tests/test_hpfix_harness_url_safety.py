"""A zone id on an IPv6 literal must not hide the metadata address. The
request goes to the bare address once the zone is stripped.
"""
from __future__ import annotations

import ipaddress

import pytest

from harness.url_safety import _check_ip, _embedded_ipv4s, _ip_is_metadata, is_safe_url_pinned


@pytest.mark.parametrize("address", ["fd00:ec2::254%eth0", "fd00:ec2::254%25eth0", "fd00:ec2::254%1"])
def test_scoped_metadata_ipv6_is_metadata(address):
    assert _ip_is_metadata(ipaddress.ip_address(address))


def test_scoped_metadata_ipv6_is_blocked_with_private_urls_on():
    ok, reason = _check_ip("fd00:ec2::254%eth0", True)
    assert not ok
    assert "metadata" in reason


def test_scoped_metadata_url_is_blocked_with_allow_private():
    ok, reason, pinned = is_safe_url_pinned("http://[fd00:ec2::254%25eth0]/", allow_private=True)
    assert not ok
    assert "metadata" in reason
    assert pinned is None


def test_scoped_metadata_url_is_blocked_with_env_hatch(monkeypatch):
    monkeypatch.setenv("HARNESS_ALLOW_PRIVATE_URLS", "1")
    ok, reason, _ = is_safe_url_pinned("http://[fd00:ec2::254%25eth0]/")
    assert not ok
    assert "metadata" in reason


def test_embedded_ipv4s_drops_zone_id():
    found = _embedded_ipv4s(ipaddress.ip_address("fd00:ec2::254%eth0"))
    assert ipaddress.ip_address("fd00:ec2::254") in found


@pytest.mark.parametrize("address", ["fd00:ec2::253%eth0", "fe80::1%eth0"])
def test_other_scoped_ipv6_still_pass_with_private_urls_on(address):
    assert not _ip_is_metadata(ipaddress.ip_address(address))
    assert _check_ip(address, True) == (True, "")


def test_other_scoped_ipv6_still_blocked_without_private_urls():
    ok, reason = _check_ip("fe80::1%eth0", False)
    assert not ok
    assert "private or reserved" in reason


def test_unscoped_metadata_ipv6_still_blocked():
    ok, reason = _check_ip("fd00:ec2::254", True)
    assert not ok
    assert "metadata" in reason
