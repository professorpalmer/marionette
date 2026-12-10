"""The metadata floor holds also when private URLs are on. It read only the
``::ffff:`` form, so a NAT64, 6to4, Teredo or IPv4-compatible IPv6 literal
that a gateway or relay delivers to 169.254.169.254 passed.
"""
from __future__ import annotations

import pytest

from harness.url_safety import _check_ip

_METADATA_FORMS = [
    "169.254.169.254",
    "::ffff:169.254.169.254",
    "64:ff9b::a9fe:a9fe",
    "2002:a9fe:a9fe::1",
    "::a9fe:a9fe",
    "2001:0:4136:e378:8000:63bf:5601:5601",
]


@pytest.mark.parametrize("address", _METADATA_FORMS)
@pytest.mark.parametrize("allow_private", [False, True])
def test_metadata_address_inside_ipv6_is_blocked(address, allow_private):
    ok, reason = _check_ip(address, allow_private)
    assert not ok
    assert "metadata" in reason


@pytest.mark.parametrize("address", ["2001:4860:4860::8888", "64:ff9b::808:808", "2002:808:808::1"])
def test_public_addresses_inside_ipv6_pass_with_private_urls_on(address):
    assert _check_ip(address, True) == (True, "")
