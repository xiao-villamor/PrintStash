"""A search remembers what is on the network and offers only what is not added yet.

The network is a ``FakeNetwork``: the detectors themselves are proved over real sockets
in ``packages/printstash-core/tests/printers/discovery``.
"""

from __future__ import annotations

import asyncio
import json
from dataclasses import replace
from datetime import datetime, timedelta
from ipaddress import IPv4Network

import pytest
from printstash_core.printers import ProviderId
from printstash_core.printers.discovery import DiscoveryMethod, host_names
from printstash_core.printers.discovery.interfaces import NetworkMode
from sqlmodel import Session, select

from app.core.config import PrinterDiscoveryNetwork, _overlay
from app.core.time import utcnow
from app.db.models import (
    DiscoveredPrinter,
    DiscoveryCadence,
    DiscoveryDetector,
    DiscoverySettings,
    Job,
    JobKind,
    JobState,
    PrinterProvider,
    ProbeMode,
)
from app.modules.printing.discovery import choices, network, store
from app.modules.printing.discovery.jobs import (
    ANNOUNCEMENTS,
    EVERYTHING,
    range_subject,
    request_search,
)
from app.modules.printing.discovery.search import MAX_PER_HOST, MAX_SIGHTINGS, Sightings
from app.modules.work.reconciler import run_pass
from tests.fakes.discovery_network import FakeNetwork, sighting

HOME = "192.168.1.0/24"
SERIAL = "01P00A000000001"

BAMBU = sighting(
    "192.168.1.50",
    provider=ProviderId.BAMBU_LAN,
    method=DiscoveryMethod.BAMBU_ANNOUNCEMENTS,
    port=8883,
    serial=SERIAL,
    name="Workshop P1S",
)
PROBED_PRUSA = sighting(provider=ProviderId.PRUSALINK, port=80)
ANNOUNCED_PRUSA = replace(PROBED_PRUSA, method=DiscoveryMethod.MDNS, name="shelf-mk4")


@pytest.fixture
def lan():
    fake = FakeNetwork(own=HOME)
    network.bind(fake)
    return fake


@pytest.fixture
def look(db_session: Session, work_engine):
    """Search on request, the way opening the panel does."""

    def run(asked: str | None = None) -> Job:
        job_id = request_search(
            db_session,
            EVERYTHING if asked is None else range_subject(IPv4Network(asked)),
            owner_user_id=None,
        )
        work_engine.drain()
        db_session.expire_all()
        job = db_session.get(Job, job_id)
        assert job is not None
        return job

    return run


def found(session: Session) -> list[str]:
    return [row.host for row in store.candidates(session)]


class TestSightings:
    def test_keeps_a_few_printers_per_machine(self):
        heard = Sightings()

        for port in range(1, 30):
            heard.report(sighting(port=port))

        assert len(heard.take()) == MAX_PER_HOST

    @pytest.mark.parametrize("named_first", [True, False])
    def test_keeps_the_name_a_printer_announces(self, named_first):
        heard = Sightings()
        probed = sighting(provider=ProviderId.PRUSALINK, port=80)
        announced = sighting(
            provider=ProviderId.PRUSALINK,
            method=DiscoveryMethod.MDNS,
            port=80,
            name="shelf-mk4",
        )

        for seen in (announced, probed) if named_first else (probed, announced):
            heard.report(seen)
        heard.report(announced)

        assert heard.take()[-1].name == "shelf-mk4"
        assert heard.take() == []
        assert heard.seen() == {("prusalink", "192.168.1.40:80")}

    def test_a_late_name_keeps_the_model_a_probe_read(self):
        heard = Sightings()
        heard.report(sighting(model="Creality K2 Plus", variant="creality_k2"))

        heard.report(sighting(method=DiscoveryMethod.MDNS, name="k2"))

        named = heard.take()[-1]
        assert (named.name, named.model, named.variant) == (
            "k2",
            "Creality K2 Plus",
            "creality_k2",
        )

    def test_keeps_a_bounded_number_in_total(self):
        heard = Sightings()

        for number in range(MAX_SIGHTINGS + 50):
            heard.report(sighting(f"10.0.{number // 200}.{number % 200 + 1}"))

        assert len(heard.take()) == MAX_SIGHTINGS

    @pytest.mark.parametrize("host", ["203.0.113.9", "127.0.0.1", "169.254.169.254"])
    def test_ignores_an_address_outside_the_home_network(self, host):
        heard = Sightings()

        heard.report(sighting(host))

        assert heard.take() == []


class TestSystemNetwork:
    @pytest.mark.parametrize("chosen", ["local", "bridge", "off"])
    def test_follows_the_deployment_setting(self, monkeypatch, chosen):
        monkeypatch.setitem(
            _overlay, "printer_discovery_network", PrinterDiscoveryNetwork(chosen)
        )

        assert network.SystemNetwork().mode() is NetworkMode(chosen)

    @pytest.mark.parametrize(
        ("chosen", "found"),
        [("local", "192.168.1.50"), ("bridge", None), ("off", None)],
    )
    def test_asks_for_local_names_only_on_the_home_network(
        self, monkeypatch, chosen, found
    ):
        monkeypatch.setitem(
            _overlay, "printer_discovery_network", PrinterDiscoveryNetwork(chosen)
        )
        monkeypatch.setattr(
            host_names, "find_host", lambda _name, **_options: "192.168.1.50"
        )

        assert network.SystemNetwork().find_host("mk4.local") == found

    def test_finds_no_local_name_when_a_socket_fails(self, monkeypatch):
        monkeypatch.setitem(
            _overlay, "printer_discovery_network", PrinterDiscoveryNetwork.LOCAL
        )

        def unavailable(_name: str, **_options: object) -> str:
            raise OSError("no route")

        monkeypatch.setattr(host_names, "find_host", unavailable)

        assert network.SystemNetwork().find_host("mk4.local") is None


class TestSchedule:
    @pytest.fixture(autouse=True)
    def configured(self, make_system_config, make_user, lan):
        make_user("owner")
        make_system_config(configured_at=utcnow())

    def test_is_hourly_without_any_choice(self, db_session):
        assert choices.schedule(db_session) == "7 * * * *"

    def test_stops_when_background_search_is_off(self, db_session):
        db_session.add(DiscoverySettings(background_enabled=False))
        db_session.commit()

        assert choices.schedule(db_session) is None

    def test_stops_where_the_deployment_turned_it_off(self, db_session, lan):
        lan.kind = NetworkMode.OFF

        assert choices.schedule(db_session) is None

    def test_follows_the_chosen_interval(self, db_session):
        db_session.add(DiscoverySettings(cadence=DiscoveryCadence.DAILY))
        db_session.commit()

        assert choices.schedule(db_session) == "7 4 * * *"

    @pytest.mark.parametrize(
        ("mode", "probes"),
        [
            pytest.param(ProbeMode.ON_DEMAND, False, id="on-demand"),
            pytest.param(ProbeMode.BACKGROUND, True, id="background"),
            pytest.param(ProbeMode.OFF, False, id="off"),
        ],
    )
    def test_asks_addresses_only_where_that_was_allowed(
        self, db_session, lan, work_engine, mode, probes
    ):
        db_session.add(DiscoverySettings(probe_mode=mode))
        db_session.commit()

        run_pass(JobKind.PRINTING_DISCOVER)
        work_engine.drain()

        assert DiscoveryMethod.MDNS in lan.ran
        assert (DiscoveryMethod.NETWORK_PROBE in lan.ran) is probes


class TestScheduleBeforeSetup:
    def test_waits_for_the_first_administrator(self, db_session, lan):
        assert choices.schedule(db_session) is None


class TestSearch:
    def test_remembers_every_printer_it_finds(self, db_session, lan, look):
        lan.answers = [BAMBU, sighting()]

        job = look()

        assert job.state is JobState.COMPLETED
        rows = {row.host: row for row in store.candidates(db_session)}
        assert rows["192.168.1.50"].provider is PrinterProvider.BAMBU_LAN
        assert rows["192.168.1.50"].serial == SERIAL
        assert rows["192.168.1.50"].name == "Workshop P1S"
        assert rows["192.168.1.40"].address == "http://192.168.1.40:7125"

    def test_follows_a_printer_to_its_new_address(self, db_session, lan, look):
        lan.answers = [BAMBU]
        look()
        moved = sighting(
            "192.168.1.99",
            provider=ProviderId.BAMBU_LAN,
            method=DiscoveryMethod.BAMBU_ANNOUNCEMENTS,
            port=8883,
            serial=SERIAL,
        )

        lan.answers = [moved]
        look()

        assert found(db_session) == ["192.168.1.99"]

    def test_searches_its_own_range_on_a_home_network(self, lan, look):
        look()

        assert (lan.probed[0], lan.probed[-1]) == ("192.168.1.1", "192.168.1.254")

    def test_asks_only_the_range_it_was_given(self, lan, look):
        look("192.168.7.8/30")

        assert lan.ran == [DiscoveryMethod.NETWORK_PROBE]
        assert lan.probed == ["192.168.7.9", "192.168.7.10"]

    def test_does_not_ask_a_printer_already_added(self, lan, look, make_printer):
        make_printer(moonraker_url="http://192.168.1.40:7125")

        look()

        assert "192.168.1.40" not in lan.probed

    def test_does_not_offer_a_printer_added_by_its_local_name(
        self, db_session, lan, look, make_printer
    ):
        make_printer(moonraker_url="http://voron.local:7125")
        lan.names["voron.local"] = "192.168.1.40"

        look()

        assert "192.168.1.40" not in lan.probed
        assert "192.168.1.40" not in found(db_session)

    def test_says_why_a_bridge_hears_nothing(self, db_session, lan, look):
        lan.kind, lan.own = NetworkMode.BRIDGE, None

        look()

        assert lan.ran == []
        reasons = {
            row.method.value: (row.outcome.value, row.reason and row.reason.value)
            for row in db_session.exec(select(DiscoveryDetector))
        }
        assert reasons == {
            "bambu_announcements": ("unavailable", "bridge_network"),
            "mdns": ("unavailable", "bridge_network"),
            "elegoo_broadcast": ("unavailable", "bridge_network"),
            "network_probe": ("unavailable", "no_range"),
        }

    def test_searches_an_allowed_range_from_a_bridge(self, db_session, lan, look):
        lan.kind, lan.own = NetworkMode.BRIDGE, None
        lan.answers = [sighting()]
        choices.remember_range(db_session, IPv4Network(HOME))
        db_session.commit()

        look()

        assert found(db_session) == ["192.168.1.40"]

    def test_keeps_going_when_one_detector_fails(self, db_session, lan, look):
        lan.broken = frozenset({DiscoveryMethod.BAMBU_ANNOUNCEMENTS})
        lan.answers = [sighting()]

        job = look()

        assert job.state is JobState.COMPLETED
        assert found(db_session) == ["192.168.1.40"]
        failed = db_session.get(DiscoveryDetector, DiscoveryMethod.BAMBU_ANNOUNCEMENTS)
        assert failed.outcome.value == "failed"
        assert failed.reason.value == "socket_unavailable"

    def test_joins_a_search_already_waiting(self, db_session, lan):
        first = request_search(db_session, EVERYTHING, owner_user_id=None)

        assert request_search(db_session, EVERYTHING, owner_user_id=None) == first

    def test_only_listens_when_the_panel_opens(self, db_session, lan, work_engine):
        request_search(db_session, ANNOUNCEMENTS, owner_user_id=None)
        work_engine.drain()

        assert set(lan.ran) == set(DiscoveryMethod) - {DiscoveryMethod.NETWORK_PROBE}


class TestExpiry:
    def test_forgets_a_printer_after_three_empty_searches(self, db_session, lan, look):
        lan.answers = [sighting()]
        look()
        lan.answers = []

        look()
        look()
        assert found(db_session) == ["192.168.1.40"]
        look()

        assert found(db_session) == []

    def test_does_not_count_a_search_that_looked_elsewhere(
        self, db_session, lan, look, make_discovered_printer
    ):
        make_discovered_printer("192.168.1.40", missed_scans=2)

        look("192.168.9.0/30")

        assert found(db_session) == ["192.168.1.40"]

    def test_forgets_a_printer_unseen_for_a_week(
        self, db_session, lan, look, make_discovered_printer
    ):
        long_ago = utcnow() - timedelta(days=8)
        make_discovered_printer(
            "192.168.9.9", first_seen_at=long_ago, last_seen_at=long_ago
        )

        look()

        assert found(db_session) == []

    def test_counts_a_printer_once_when_its_name_comes_late(self, db_session, look):
        class LateNames(FakeNetwork):
            async def browse_mdns(self, report):
                await asyncio.sleep(0.05)
                await super().browse_mdns(report)

        network.bind(LateNames(own=HOME, answers=[PROBED_PRUSA, ANNOUNCED_PRUSA]))

        job = look()

        assert [row.name for row in store.candidates(db_session)] == ["shelf-mk4"]
        assert json.loads(job.status_json)["result"] == {"found": 1}

    def test_an_address_search_keeps_the_announced_name(self, db_session, lan, look):
        lan.answers = [ANNOUNCED_PRUSA, PROBED_PRUSA]
        look()

        look("192.168.1.40/32")

        assert [row.name for row in store.candidates(db_session)] == ["shelf-mk4"]

    def test_keeps_a_hidden_printer_hidden(self, db_session, lan, look):
        lan.answers = [sighting()]
        look()
        (row,) = store.candidates(db_session)
        row.dismissed_at = utcnow()
        db_session.commit()
        lan.answers = []
        for _ in range(4):
            look()

        lan.answers = [sighting()]
        look()

        (row,) = store.candidates(db_session)
        assert row.dismissed_at is not None


class TestRecord:
    def test_stops_at_the_number_worth_showing(self, db_session, monkeypatch):
        monkeypatch.setattr(store, "MAX_REMEMBERED", 2)
        now = datetime(2026, 1, 1)

        store.record(
            db_session,
            [sighting(f"192.168.1.{last}") for last in range(1, 6)],
            now=now,
        )
        db_session.commit()

        assert len(db_session.exec(select(DiscoveredPrinter)).all()) == 2


class TestConfiguredPrinters:
    @pytest.mark.parametrize(
        ("configured", "offered"),
        [
            pytest.param("http://192.168.1.40:7125", False, id="same-endpoint"),
            pytest.param("http://192.168.1.40", False, id="behind-its-web-port"),
            pytest.param("http://192.168.1.40:7126", True, id="second-instance"),
            pytest.param("http://192.168.1.41:7125", True, id="another-machine"),
        ],
    )
    def test_compares_the_whole_endpoint(
        self, db_session, make_printer, make_discovered_printer, configured, offered
    ):
        make_discovered_printer("192.168.1.40")
        make_printer(moonraker_url=configured)

        assert bool(found(db_session)) is offered

    def test_recognises_a_serial_at_another_address(
        self, db_session, make_printer, make_discovered_printer
    ):
        make_discovered_printer(
            "192.168.1.50",
            provider=PrinterProvider.BAMBU_LAN,
            identity=SERIAL,
            serial=SERIAL,
            port=8883,
        )
        make_printer(
            provider=PrinterProvider.BAMBU_LAN,
            bambu_host="192.168.1.7",
            bambu_serial=SERIAL.lower(),
        )

        assert found(db_session) == []

    def test_offers_a_printer_whose_entry_was_removed(
        self, db_session, make_printer, make_discovered_printer
    ):
        make_discovered_printer("192.168.1.40")
        make_printer(moonraker_url="http://192.168.1.40:7125", trashed=True)

        assert found(db_session) == ["192.168.1.40"]

    def test_recognises_a_printer_reached_by_name(
        self, db_session, make_printer, make_discovered_printer
    ):
        make_printer(moonraker_url="http://voron.home:7125")

        assert store.configured_names(db_session) == ["voron.home"]
        configured = store.configured_printers(
            db_session, {"voron.home": "192.168.1.40"}
        )

        assert configured.includes(
            PrinterProvider.MOONRAKER, None, "192.168.1.40", 7125
        )

    def test_survives_a_printer_without_an_address(self, db_session, make_printer):
        make_printer(provider=PrinterProvider.OCTOPRINT, octoprint_url=None)

        assert store.configured_names(db_session) == []
        assert store.candidates(db_session) == []

    @pytest.mark.parametrize(
        "address", ["http://192.168.1.50:71z5", "http://[192.168.1.50"]
    )
    def test_survives_a_printer_with_a_malformed_address(
        self, db_session, make_printer, address
    ):
        make_printer(moonraker_url=address)

        assert store.configured_printers(db_session).endpoints == {}
