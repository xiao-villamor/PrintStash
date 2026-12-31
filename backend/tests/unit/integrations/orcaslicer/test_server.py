"""Reads the address a person types, the one part of the connection they can get wrong."""

from __future__ import annotations

import pytest


class TestParseAddress:
    @pytest.mark.parametrize(
        ("typed", "address"),
        [
            pytest.param("192.168.1.20:3000", "http://192.168.1.20:3000", id="ip-port"),
            pytest.param("printstash.local", "http://printstash.local", id="mdns"),
            pytest.param("nas", "http://nas", id="bare-name"),
            pytest.param(
                "prints.example.com", "https://prints.example.com", id="public"
            ),
            pytest.param(
                "prints.example.com:3000",
                "http://prints.example.com:3000",
                id="public-port",
            ),
            pytest.param(" https://nas:8443/ ", "https://nas:8443", id="spaces"),
            pytest.param("http://nas/stash/", "http://nas/stash", id="subpath"),
            pytest.param("http://nas:3000/slicer", "http://nas:3000", id="slicer-url"),
            pytest.param("[fd00::1]:3000", "http://[fd00::1]:3000", id="ipv6"),
        ],
    )
    def test_completes_what_was_typed(self, orca, typed, address):
        assert str(orca.plugin.server.parse_address(typed)) == address

    @pytest.mark.parametrize(
        "typed",
        [
            pytest.param("", id="empty"),
            pytest.param("ftp://nas", id="other-protocol"),
            pytest.param("http://nas:port", id="bad-port"),
            pytest.param("http://user:secret@nas", id="credentials"),
            pytest.param("my printer", id="space"),
            pytest.param("http://nas/?token=1", id="query"),
        ],
    )
    def test_refuses_what_is_not_an_address(self, orca, typed):
        server = orca.plugin.server

        with pytest.raises(server.ServerError) as refused:
            server.parse_address(typed)

        assert refused.value.problem is server.Problem.ADDRESS_INVALID
