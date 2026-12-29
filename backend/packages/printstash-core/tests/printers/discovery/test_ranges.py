"""A probe reaches private IPv4 networks of at most a /24, and nothing else."""

from __future__ import annotations

import ipaddress

import pytest

from printstash_core.printers.discovery import ranges
from printstash_core.printers.discovery.ranges import LanRangeError, RangeProblem


class TestIsPrivateHost:
    @pytest.mark.parametrize(
        ("host", "private"),
        [
            pytest.param("10.0.0.1", True, id="ten-block"),
            pytest.param("172.31.255.254", True, id="end-of-172-block"),
            pytest.param("172.32.0.1", False, id="after-172-block"),
            pytest.param("192.168.1.9", True, id="home-block"),
            pytest.param("127.0.0.1", False, id="loopback"),
            pytest.param("169.254.169.254", False, id="cloud-metadata"),
            pytest.param("100.64.0.1", False, id="carrier-nat"),
            pytest.param("8.8.8.8", False, id="public"),
            pytest.param("fd00::1", False, id="unique-local-ipv6"),
            pytest.param("printer.local", False, id="name"),
        ],
    )
    def test_accepts_only_rfc1918_addresses(self, host, private):
        assert ranges.is_private_host(host) is private


class TestParseLanRange:
    @pytest.mark.parametrize(
        ("value", "network"),
        [
            pytest.param("192.168.1.0/24", "192.168.1.0/24", id="largest"),
            pytest.param(" 192.168.1.77/24 ", "192.168.1.0/24", id="host-bits"),
            pytest.param("10.1.2.3/32", "10.1.2.3/32", id="one-host"),
        ],
    )
    def test_reads_a_private_range(self, value, network):
        assert ranges.parse_lan_range(value) == ipaddress.IPv4Network(network)

    @pytest.mark.parametrize(
        ("value", "problem"),
        [
            pytest.param("192.168.0.0/23", RangeProblem.TOO_LARGE, id="over-max"),
            pytest.param("10.0.0.0/8", RangeProblem.TOO_LARGE, id="whole-block"),
            pytest.param("8.8.8.0/24", RangeProblem.NOT_PRIVATE, id="public"),
            pytest.param("127.0.0.0/24", RangeProblem.NOT_PRIVATE, id="loopback"),
            pytest.param("169.254.169.0/24", RangeProblem.NOT_PRIVATE, id="link-local"),
            pytest.param("0.0.0.0/0", RangeProblem.NOT_PRIVATE, id="everything"),
            pytest.param("fd00::/120", RangeProblem.INVALID, id="ipv6"),
            pytest.param("192.168.1.0/24;ls", RangeProblem.INVALID, id="junk"),
            pytest.param("", RangeProblem.INVALID, id="empty"),
        ],
    )
    def test_refuses_any_other_range(self, value, problem):
        with pytest.raises(LanRangeError) as refused:
            ranges.parse_lan_range(value)

        assert refused.value.problem is problem


class TestRangeAround:
    def test_returns_the_24_that_holds_an_address(self):
        assert str(ranges.range_around("192.168.40.17")) == "192.168.40.0/24"


class TestRangeHosts:
    def test_yields_each_host_once_without_the_skipped_ones(self):
        networks = [
            ipaddress.IPv4Network("10.0.0.0/30"),
            ipaddress.IPv4Network("10.0.0.0/29"),
        ]

        hosts = list(ranges.range_hosts(networks, skip=frozenset({"10.0.0.2"})))

        assert hosts == ["10.0.0.1", "10.0.0.3", "10.0.0.4", "10.0.0.5", "10.0.0.6"]

    def test_refuses_an_oversized_network_built_elsewhere(self):
        with pytest.raises(LanRangeError):
            next(ranges.range_hosts([ipaddress.IPv4Network("10.0.0.0/16")]))
