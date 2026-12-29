"""Only a superuser sees the network around PrintStash or makes it search."""

from __future__ import annotations

import pytest
from printstash_core.printers.discovery.interfaces import NetworkMode
from sqlmodel import select

from app.db.models import DiscoveryRange, Job
from app.modules.printing.discovery import network
from tests.fakes.discovery_network import FakeNetwork, sighting

URL = "/api/v1/printer-discovery"
CHOICES = {
    "background_enabled": True,
    "cadence": "hourly",
    "probe_mode": "on_demand",
    "ranges": [],
}


@pytest.fixture
def bridge():
    fake = FakeNetwork(kind=NetworkMode.BRIDGE, attached=("172.18.0.0/16",))
    network.bind(fake)
    return fake


@pytest.fixture
def lan():
    fake = FakeNetwork(own="192.168.1.0/24")
    network.bind(fake)
    return fake


class TestAccess:
    @pytest.mark.parametrize(
        ("method", "path", "body"),
        [
            pytest.param("GET", "", None, id="read"),
            pytest.param("POST", "/scan", {}, id="scan"),
            pytest.param("PUT", "/settings", CHOICES, id="settings"),
            pytest.param("PATCH", "/printers/1", {"dismissed": True}, id="hide"),
        ],
    )
    def test_refuses_another_user(
        self,
        client,
        db_session,
        user_headers,
        make_discovered_printer,
        method,
        path,
        body,
    ):
        make_discovered_printer()

        refused = client.request(
            method, f"{URL}{path}", json=body, headers=user_headers("operator")
        )
        anonymous = client.request(method, f"{URL}{path}", json=body)

        assert (refused.status_code, anonymous.status_code) == (403, 401)
        assert "192.168.1.40" not in refused.text
        assert db_session.exec(select(Job)).all() == []


class TestReadDiscovery:
    def test_lists_what_was_found(
        self, client, auth_headers, lan, make_discovered_printer
    ):
        make_discovered_printer(name="voron", model="Voron 2.4")
        make_discovered_printer("192.168.1.41", dismissed=True)

        body = client.get(URL, headers=auth_headers).json()

        assert body["network_mode"] == "local"
        assert body["own_range"] == "192.168.1.0/24"
        assert body["active_job_id"] is None
        assert [
            (item["host"], item["name"], item["model"], item["dismissed"])
            for item in body["printers"]
        ] == [
            ("192.168.1.40", "voron", "Voron 2.4", False),
            ("192.168.1.41", None, None, True),
        ]

    @pytest.mark.parametrize(
        ("host", "suggested"),
        [
            pytest.param("192.168.1.10:3000", "192.168.1.0/24", id="home-address"),
            pytest.param("172.18.0.5:3000", None, id="the-bridge-itself"),
            pytest.param("printstash.example", None, id="name"),
            pytest.param("203.0.113.9", None, id="public-address"),
        ],
    )
    def test_guesses_a_range_from_the_address_in_use(
        self, client, auth_headers, bridge, host, suggested
    ):
        body = client.get(URL, headers=auth_headers | {"Host": host}).json()

        assert body["network_mode"] == "bridge"
        assert body["suggested_range"] == suggested

    def test_stops_guessing_once_a_range_is_known(self, client, auth_headers, bridge):
        headers = auth_headers | {"Host": "192.168.1.10"}
        client.post(f"{URL}/scan", json={"range": "10.0.0.0/24"}, headers=headers)

        body = client.get(URL, headers=headers).json()

        assert body["suggested_range"] is None
        assert body["settings"]["ranges"] == ["10.0.0.0/24"]


class TestStartScan:
    def test_offers_what_the_search_finds(self, client, auth_headers, lan, work_engine):
        lan.answers = [sighting()]

        started = client.post(f"{URL}/scan", json={}, headers=auth_headers)
        waiting = client.get(URL, headers=auth_headers).json()
        work_engine.drain()
        done = client.get(URL, headers=auth_headers).json()

        assert started.status_code == 202
        assert waiting["active_job_id"] == started.json()["job_id"]
        assert done["active_job_id"] is None
        assert [item["host"] for item in done["printers"]] == ["192.168.1.40"]

    @pytest.mark.parametrize(
        ("value", "code"),
        [
            pytest.param("8.8.8.0/24", "discovery_range_not_private", id="public"),
            pytest.param("10.0.0.0/16", "discovery_range_too_large", id="over-max"),
            pytest.param("printer.local", "discovery_range_invalid", id="name"),
        ],
    )
    def test_refuses_a_range_outside_the_home_network(
        self, client, auth_headers, db_session, bridge, value, code
    ):
        refused = client.post(
            f"{URL}/scan", json={"range": value}, headers=auth_headers
        )

        assert (refused.status_code, refused.json()["detail"]) == (422, code)
        assert db_session.exec(select(DiscoveryRange)).all() == []
        assert db_session.exec(select(Job)).all() == []

    def test_refuses_to_search_where_the_deployment_turned_it_off(
        self, client, auth_headers, db_session, lan
    ):
        lan.kind = NetworkMode.OFF

        refused = client.post(f"{URL}/scan", json={}, headers=auth_headers)

        assert (refused.status_code, refused.json()["detail"]) == (409, "discovery_off")
        assert db_session.exec(select(Job)).all() == []

    def test_refuses_a_fifth_range(self, client, auth_headers, bridge):
        for number in range(4):
            allowed = {"range": f"10.0.{number}.0/24"}
            client.post(f"{URL}/scan", json=allowed, headers=auth_headers)

        refused = client.post(
            f"{URL}/scan", json={"range": "10.0.9.0/24"}, headers=auth_headers
        )

        assert refused.status_code == 409
        assert refused.json()["detail"] == "discovery_ranges_full"

    def test_refuses_a_range_while_probing_is_off(self, client, auth_headers, bridge):
        client.put(
            f"{URL}/settings",
            json=CHOICES | {"probe_mode": "off"},
            headers=auth_headers,
        )

        refused = client.post(
            f"{URL}/scan", json={"range": "10.0.0.0/24"}, headers=auth_headers
        )

        assert refused.json()["detail"] == "discovery_probe_disabled"


class TestUpdateSettings:
    def test_replaces_every_choice(self, client, auth_headers, lan):
        chosen = {
            "background_enabled": False,
            "cadence": "daily",
            "probe_mode": "background",
            "ranges": ["10.0.0.9/24", "10.0.1.0/24"],
        }
        client.put(
            f"{URL}/settings",
            json=CHOICES | {"ranges": ["10.0.5.0/24"]},
            headers=auth_headers,
        )

        saved = client.put(f"{URL}/settings", json=chosen, headers=auth_headers)

        assert saved.status_code == 200
        assert saved.json() == chosen | {"ranges": ["10.0.0.0/24", "10.0.1.0/24"]}
        read = client.get(URL, headers=auth_headers).json()
        assert read["settings"] == saved.json()

    @pytest.mark.parametrize(
        "change",
        [
            pytest.param({"ranges": ["10.0.0.0/8"]}, id="range-over-max"),
            pytest.param(
                {"ranges": [f"10.0.{n}.0/24" for n in range(5)]}, id="five-ranges"
            ),
            pytest.param({"cadence": "every_minute"}, id="unknown-cadence"),
        ],
    )
    def test_refuses_an_invalid_choice(self, client, auth_headers, db_session, change):
        refused = client.put(
            f"{URL}/settings", json=CHOICES | change, headers=auth_headers
        )

        assert refused.status_code == 422
        assert db_session.exec(select(DiscoveryRange)).all() == []


class TestUpdateCandidate:
    def test_toggles_a_hidden_printer(
        self, client, auth_headers, make_discovered_printer
    ):
        found = make_discovered_printer()

        for dismissed in (True, False):
            changed = client.patch(
                f"{URL}/printers/{found.id}",
                json={"dismissed": dismissed},
                headers=auth_headers,
            )

            assert changed.json()["dismissed"] is dismissed

    def test_reports_a_printer_that_is_gone(self, client, auth_headers):
        missing = client.patch(
            f"{URL}/printers/9", json={"dismissed": True}, headers=auth_headers
        )

        assert missing.status_code == 404
