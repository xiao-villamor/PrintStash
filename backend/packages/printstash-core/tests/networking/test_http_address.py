"""Refusing an operator-entered address before the network layer sees it.

``httpx`` raises its own error for a non-numeric port. The other shapes escape
as an ``ExceptionGroup`` or a ``UnicodeError`` once a request is under way, which
no transport handler expects, so all of them become one error up front.
"""

from __future__ import annotations

import httpx
import pytest

from printstash_core.networking.http_address import require_http_address

MALFORMED_ADDRESSES = [
    pytest.param("http://printer.local:71z5", id="letters-in-port"),
    pytest.param("http://printer.local:65536", id="port-past-the-range"),
    pytest.param("http://[::1", id="unclosed-ipv6"),
    pytest.param("http://xn--/", id="malformed-international-name"),
    pytest.param("http://printer.local\x00", id="control-character"),
]


class TestRequireHttpAddress:
    @pytest.mark.parametrize("address", MALFORMED_ADDRESSES)
    def test_refuses_a_malformed_address(self, address: str) -> None:
        with pytest.raises(httpx.InvalidURL):
            require_http_address(address)

    @pytest.mark.parametrize(
        "address",
        [
            "http://printer.local",
            "http://printer.local:65535/base",
            "https://192.168.1.50:7125",
            "http://[fe80::1]:80",
            "http://impresora-ñ.local",
            "printer.local:7125",
        ],
    )
    def test_accepts_an_address_a_request_can_use(self, address: str) -> None:
        require_http_address(address)
