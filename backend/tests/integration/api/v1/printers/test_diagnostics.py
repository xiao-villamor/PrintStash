"""Why a printer does not connect, and a report that can be sent to a stranger.

The report leaves the installation in someone's message or issue, so it must
not identify the printer, whatever the printer or an error says. Only an
administrator of the printer can ask for it. No test here opens a connection.
"""

from __future__ import annotations

import json
from unittest.mock import AsyncMock

import pytest
from printstash_core.printers import ProviderError

from app.api.v1 import printer_diagnostics
from app.db.models import PrinterProvider, PrinterRole
from app.modules.printing import connection_checks, observations
from app.modules.printing.printer_provider import BambuLanProvider, MoonrakerProvider
from tests.factories import build_printer
from tests.integration.api.v1.printers._helpers import grant_printer, user_headers

SERIAL = "01P00A000000001"
ADDRESS = "192.0.2.10"
ACCESS_CODE = "31415926"
IDENTITY = (SERIAL, SERIAL.lower(), ADDRESS, ACCESS_CODE, "Studio by the window")


def _reply(**status):
    return {"result": {"status": status}}


@pytest.fixture
def bambu(db_session):
    return build_printer(
        db_session,
        name="Studio by the window",
        provider=PrinterProvider.BAMBU_LAN,
        moonraker_url="",
        bambu_host=ADDRESS,
        bambu_serial=SERIAL,
        bambu_access_code=ACCESS_CODE,
    )


@pytest.fixture
def ports(monkeypatch):
    """Ports of the printer that answer. Every other one refuses."""
    opened: set[int] = {8883, 990}

    async def dial(_host: str, port: int) -> None:
        if port not in opened:
            raise ConnectionRefusedError(111, f"{ADDRESS}:{port}")

    monkeypatch.setattr(connection_checks, "_dial", dial)
    return opened


@pytest.fixture
def bambu_says(monkeypatch):
    status = AsyncMock(return_value=_reply())
    monkeypatch.setattr(BambuLanProvider, "query_status", status)
    return status


@pytest.fixture
def ask(client, auth_headers):
    def get(printer, what, headers=auth_headers):
        return client.get(f"/api/v1/printers/{printer.id}/{what}", headers=headers)

    return get


def _failed(response):
    body = response.json()
    return [
        (check["name"], check["code"]) for check in body["checks"] if not check["ok"]
    ]


class TestDiagnostics:
    def test_a_bambu_printer_passes_every_check(self, ask, bambu, bambu_says, ports):
        body = ask(bambu, "diagnostics").json()

        assert (body["ok"], [check["name"] for check in body["checks"]]) == (
            True,
            [
                "configuration",
                "address",
                "provider_info",
                "live_status",
                "file_transfer",
                "developer_mode",
            ],
        )

    @pytest.mark.parametrize("what", ["diagnostics", "diagnostic-report"])
    def test_holds_no_database_connection_while_the_printer_answers(
        self, ask, bambu, bambu_says, ports, monkeypatch, what
    ):
        sessions, idle = [], []
        find = printer_diagnostics.get_or_404

        def remember(session, *args):
            sessions.append(session)
            return find(session, *args)

        async def answer(*_):
            idle.append(not sessions[-1].in_transaction())
            return _reply()

        monkeypatch.setattr(printer_diagnostics, "get_or_404", remember)
        bambu_says.side_effect = answer

        assert ask(bambu, what).status_code == 200
        assert idle
        assert all(idle)

    def test_a_silent_printer_with_its_port_closed_says_so_first(
        self, ask, bambu, bambu_says, ports
    ):
        bambu_says.side_effect = ProviderError("x", code="provider_transport_error")
        ports.clear()

        assert _failed(ask(bambu, "diagnostics")) == [
            ("reachable", "printer_port_closed"),
            ("live_status", "provider_transport_error"),
        ]

    @pytest.mark.parametrize("error", [TimeoutError(), OSError(113, "No route")])
    def test_a_printer_that_is_off_is_unreachable(
        self, ask, bambu, bambu_says, monkeypatch, error
    ):
        bambu_says.side_effect = ProviderError("x", code="provider_timeout")
        monkeypatch.setattr(connection_checks, "_dial", AsyncMock(side_effect=error))

        assert _failed(ask(bambu, "diagnostics"))[0] == (
            "reachable",
            "printer_unreachable",
        )

    @pytest.mark.parametrize(
        "code", ["provider_authentication_failed", "bambu_serial_mismatch"]
    )
    def test_a_printer_that_answered_is_not_asked_whether_it_is_there(
        self, ask, bambu, bambu_says, ports, code
    ):
        bambu_says.side_effect = ProviderError("x", code=code)

        assert _failed(ask(bambu, "diagnostics")) == [("live_status", code)]

    def test_says_when_files_cannot_be_sent(self, ask, bambu, bambu_says, ports):
        ports.remove(990)

        assert _failed(ask(bambu, "diagnostics")) == [
            ("file_transfer", "printer_file_port_closed")
        ]

    def test_says_when_developer_mode_is_off(self, ask, bambu, bambu_says, ports):
        bambu_says.return_value = _reply(device={"developer_mode": "off"})

        assert _failed(ask(bambu, "diagnostics")) == [
            ("developer_mode", "bambu_developer_mode_off")
        ]

    def test_other_printers_are_asked_at_the_port_of_their_address(
        self, ask, db_session, monkeypatch, ports
    ):
        printer = build_printer(db_session, moonraker_url=f"http://{ADDRESS}:7125")
        offline = AsyncMock(
            side_effect=ProviderError("x", code="provider_transport_error")
        )
        monkeypatch.setattr(MoonrakerProvider, "info", offline)
        monkeypatch.setattr(MoonrakerProvider, "query_status", offline)
        ports.add(7125)

        assert [name for name, _ in _failed(ask(printer, "diagnostics"))] == [
            "provider_info",
            "live_status",
        ]


class TestDiagnosticReport:
    def test_describes_the_printer_without_identifying_it(
        self, ask, bambu, bambu_says, ports
    ):
        bambu_says.return_value = _reply(
            print_stats={"state": "paused", "stage": "paused_filament_runout"},
            net={"ip": ADDRESS},
        )

        report = ask(bambu, "diagnostic-report").json()

        assert (report["provider"], report["model"], report["checks"][0]) == (
            "bambu_lan",
            "Bambu Lab P1S",
            {"name": "configuration", "ok": True, "problem": None},
        )
        assert [word for word in IDENTITY if word in json.dumps(report)] == []

    @pytest.mark.parametrize(
        "error",
        [
            ProviderError(f"refused by {ADDRESS} with {ACCESS_CODE}", code=SERIAL),
            ProviderError(
                f"rtsps://bblp:{ACCESS_CODE}@{ADDRESS}:322/",
                code="provider_transport_error",
            ),
        ],
        ids=["code", "url"],
    )
    def test_an_error_leaves_as_its_reason_alone(
        self, ask, bambu, bambu_says, ports, error
    ):
        bambu_says.side_effect = error

        report = ask(bambu, "diagnostic-report").text

        assert [word for word in IDENTITY if word in report] == []

    def test_keeps_the_last_known_status_of_a_connected_printer(
        self, ask, bambu, bambu_says, ports, monkeypatch
    ):
        known = {
            "print_stats": {"state": "printing", "filename": f"{SERIAL}.gcode"},
            "device": {"firmware": "01.09.01.00", "wifi_dbm": -52},
        }
        monkeypatch.setattr(observations, "snapshots", lambda *_: {bambu.id: known})

        report = ask(bambu, "diagnostic-report").json()

        assert (report["status"], report["status_withheld"]) == (
            {
                "print_stats": {"state": "printing"},
                "device": {"firmware": "01.09.01.00", "wifi_dbm": -52},
            },
            1,
        )

    def test_a_printer_that_never_connected_still_gets_one(
        self, ask, bambu, bambu_says, ports
    ):
        bambu_says.side_effect = ProviderError("x", code="provider_timeout")
        ports.clear()

        report = ask(bambu, "diagnostic-report").json()

        assert (
            report["status"],
            report["said_before"],
            [check["problem"] for check in report["checks"] if not check["ok"]],
        ) == (
            {},
            {"heard_here": False, "messages": []},
            ["printer_port_closed", "provider_timeout"],
        )

    def test_a_provider_without_raw_messages_reports_what_was_read_from_it(
        self, ask, db_session, monkeypatch
    ):
        printer = build_printer(db_session, moonraker_url=f"http://{ADDRESS}:7125")
        status = AsyncMock(return_value=_reply(webhooks={"state": "ready"}))
        monkeypatch.setattr(MoonrakerProvider, "info", AsyncMock(return_value={}))
        monkeypatch.setattr(MoonrakerProvider, "query_status", status)

        report = ask(printer, "diagnostic-report").json()

        assert [
            (message["kind"], message["content"])
            for message in report["said_while_checking"]
        ] == [("status", {"webhooks": {"state": "ready"}})]


class TestAccess:
    @pytest.mark.parametrize("what", ["diagnostic-report", "messages"])
    @pytest.mark.parametrize(
        "role", [PrinterRole.VIEW, PrinterRole.PRINT, PrinterRole.CONTROL]
    )
    def test_only_an_administrator_of_the_printer_gets_it(
        self, ask, db_session, bambu, bambu_says, what, role
    ):
        headers = user_headers(db_session, "helper")
        grant_printer(db_session, "helper", bambu, role)

        assert ask(bambu, what, headers).status_code == 403
        bambu_says.assert_not_awaited()

    @pytest.mark.parametrize("what", ["diagnostic-report", "messages"])
    def test_a_stranger_does_not_learn_that_the_printer_exists(
        self, ask, db_session, bambu, bambu_says, what
    ):
        headers = user_headers(db_session, "stranger")

        assert ask(bambu, what, headers).status_code in (403, 404)
        bambu_says.assert_not_awaited()


class TestMessages:
    def test_says_when_nothing_was_heard_in_this_process(self, ask, bambu):
        assert ask(bambu, "messages").json() == {"heard_here": False, "messages": []}
