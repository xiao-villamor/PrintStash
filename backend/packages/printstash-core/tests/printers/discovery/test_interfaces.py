"""A container on a bridge must know that it cannot hear the home network."""

from __future__ import annotations

import ipaddress
import socket
from pathlib import Path

import pytest

from printstash_core.printers.discovery import interfaces
from printstash_core.printers.discovery.interfaces import LanInterface, NetworkMode


def interface(name: str) -> LanInterface:
    return LanInterface(name, ipaddress.IPv4Interface("172.18.0.4/16"))


@pytest.fixture
def sys_net(tmp_path: Path) -> Path:
    for name, index, link, kind in (
        ("eth0", 2, 41, ""),
        ("lan0", 3, 7, "DEVTYPE=macvlan\n"),
        ("eno1", 2, 2, ""),
    ):
        device = tmp_path / name
        device.mkdir()
        (device / "ifindex").write_text(f"{index}\n")
        (device / "iflink").write_text(f"{link}\n")
        (device / "uevent").write_text(f"{kind}INTERFACE={name}\n")
    return tmp_path


class TestNetworkMode:
    @pytest.mark.parametrize(
        ("names", "containerised", "mode"),
        [
            pytest.param(["eth0"], True, NetworkMode.BRIDGE, id="docker-bridge"),
            pytest.param(["lan0"], True, NetworkMode.LOCAL, id="macvlan"),
            pytest.param(["eth0", "lan0"], True, NetworkMode.LOCAL, id="both"),
            pytest.param(["eno1"], True, NetworkMode.LOCAL, id="host-network"),
            pytest.param(["eth0"], False, NetworkMode.LOCAL, id="no-container"),
            pytest.param(["gone"], True, NetworkMode.BRIDGE, id="unreadable"),
            pytest.param([], True, NetworkMode.BRIDGE, id="no-private-address"),
        ],
    )
    def test_tells_a_bridge_from_the_home_network(
        self, sys_net, names, containerised, mode
    ):
        found = interfaces.network_mode(
            tuple(interface(name) for name in names),
            containerised=containerised,
            sys_net=sys_net,
        )

        assert found is mode


class TestInContainer:
    def test_recognises_a_marker_file(self, tmp_path):
        marker = tmp_path / "containerenv"
        assert not interfaces.in_container({}, (marker,))

        marker.touch()

        assert interfaces.in_container({}, (marker,))

    def test_recognises_kubernetes(self):
        assert interfaces.in_container({"KUBERNETES_SERVICE_HOST": "10.0.0.1"}, ())


class TestLanInterfaces:
    def test_lists_only_private_addresses(self):
        assert all(item.network.is_private for item in interfaces.lan_interfaces())


class TestPrimaryHost:
    def test_returns_only_an_address_it_was_given(self):
        assert interfaces.primary_host(()) is None

    def test_finds_the_address_other_networks_are_reached_from(self, monkeypatch):
        monkeypatch.setattr(interfaces, "_DOCUMENTATION_HOST", ("127.0.0.1", 9))
        loopback = LanInterface("lo", ipaddress.IPv4Interface("127.0.0.1/8"))

        assert interfaces.primary_host((loopback,)) == "127.0.0.1"

    def test_finds_none_without_a_route(self, monkeypatch):
        class Unrouted(socket.socket):
            def connect(self, address):
                raise OSError("Network is unreachable")

        monkeypatch.setattr(socket, "socket", Unrouted)

        assert interfaces.primary_host((interface("eth0"),)) is None
