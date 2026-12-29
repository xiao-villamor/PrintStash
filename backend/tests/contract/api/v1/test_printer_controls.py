"""Controls of a printer, over HTTP, against the emulator of its protocol.

A command that was never sent answers 409 and one that may have arrived answers
502, because only the first is safe to try again. If this file goes red, someone
without the control role can change a machine, or a person is told that a command
failed when the printer may have carried it out.
"""

from __future__ import annotations

import pytest
from printstash_core.printers.bambu import BambuClient

from app.api.v1 import printer_controls
from app.db.models import PrinterProvider, PrinterRole
from tests.factories import build_printer
from tests.fakes.bambu_printer import ACCESS_CODE, SERIAL, emulated_printer
from tests.integration.api.v1.printers._helpers import grant_printer, user_headers

SIGNED_COMMANDS_ONLY = "20000000"


def _status(**fields):
    return {"print": {"command": "push_status", "msg": 0, **fields}}


@pytest.fixture
def printer(db_session):
    return build_printer(
        db_session,
        name="Bambu",
        provider=PrinterProvider.BAMBU_LAN,
        bambu_host="127.0.0.1",
        bambu_serial=SERIAL,
        bambu_access_code=ACCESS_CODE,
    )


@pytest.fixture
def emulated(tmp_path, monkeypatch):
    with emulated_printer(monkeypatch, tmp_path) as bambu:
        yield bambu


@pytest.fixture
def operator(db_session, printer):
    """May control this printer and nothing more."""
    headers = user_headers(db_session, "operator")
    grant_printer(db_session, "operator", printer, PrinterRole.CONTROL)
    return headers


class TestSetLight:
    def test_turns_the_light_on_with_the_control_role(
        self, client, operator, printer, emulated
    ):
        reply = client.post(
            f"/api/v1/printers/{printer.id}/light",
            json={"light": "chamber", "on": True},
            headers=operator,
        )

        assert reply.status_code == 200, reply.text
        assert emulated.panel.light is True

    def test_switches_the_second_light_alone(self, client, operator, printer, emulated):
        emulated.panel.second_light = False

        reply = client.post(
            f"/api/v1/printers/{printer.id}/light",
            json={"light": "chamber_2", "on": True},
            headers=operator,
        )

        assert reply.status_code == 200, reply.text
        assert (emulated.panel.light, emulated.panel.second_light) == (False, True)

    def test_reports_a_light_that_the_printer_did_not_confirm(
        self, client, operator, printer, tmp_path, monkeypatch
    ):
        with emulated_printer(monkeypatch, tmp_path, acknowledge_only=True) as bambu:
            bambu.panel.functions = SIGNED_COMMANDS_ONLY
            reply = client.post(
                f"/api/v1/printers/{printer.id}/light",
                json={"light": "chamber", "on": True},
                headers=operator,
            )

        assert (reply.status_code, reply.json()["detail"]) == (
            502,
            "bambu_command_outcome_unknown",
        )
        assert len(bambu.sent("system")) == 1

    def test_refuses_a_viewer(self, client, db_session, printer, emulated):
        viewer = user_headers(db_session, "viewer")
        grant_printer(db_session, "viewer", printer, PrinterRole.VIEW)

        reply = client.post(
            f"/api/v1/printers/{printer.id}/light",
            json={"light": "chamber", "on": True},
            headers=viewer,
        )

        assert reply.status_code == 403
        assert emulated.wires == []

    @pytest.mark.parametrize(
        ("report", "refusal"),
        [
            (
                _status(lights_report=[{"node": "chamber_light", "mode": "off"}]),
                "bambu_state_unknown",
            ),
            (_status(gcode_state="IDLE"), "bambu_light_not_reported"),
        ],
    )
    def test_sends_nothing_the_report_does_not_allow(
        self, client, auth_headers, printer, tmp_path, monkeypatch, report, refusal
    ):
        with emulated_printer(monkeypatch, tmp_path, pushall_report=report) as bambu:
            reply = client.post(
                f"/api/v1/printers/{printer.id}/light",
                json={"light": "chamber", "on": True},
                headers=auth_headers,
            )

        assert (reply.status_code, reply.json()["detail"]) == (409, refusal)
        assert bambu.sent("system") == []

    def test_refuses_another_kind_of_printer(self, client, auth_headers, db_session):
        other = build_printer(db_session, name="Ender")

        reply = client.post(
            f"/api/v1/printers/{other.id}/light",
            json={"light": "chamber", "on": True},
            headers=auth_headers,
        )

        assert (reply.status_code, reply.json()["detail"]) == (
            409,
            "operation_not_supported_for_provider",
        )


class TestSetSpeedProfile:
    def test_changes_the_speed_of_a_print(self, client, operator, printer, emulated):
        emulated.sim.start("part.gcode")

        reply = client.post(
            f"/api/v1/printers/{printer.id}/speed-profile",
            json={"profile": "silent"},
            headers=operator,
        )

        assert reply.status_code == 200, reply.text
        assert emulated.panel.speed_level == 1

    def test_refuses_an_idle_printer(self, client, operator, printer, emulated):
        reply = client.post(
            f"/api/v1/printers/{printer.id}/speed-profile",
            json={"profile": "sport"},
            headers=operator,
        )

        assert (reply.status_code, reply.json()["detail"]) == (
            409,
            "bambu_not_printing",
        )
        assert emulated.sent("print") == []

    def test_refuses_a_printer_without_developer_mode(
        self, client, operator, printer, emulated
    ):
        emulated.sim.start("part.gcode")
        emulated.panel.functions = SIGNED_COMMANDS_ONLY

        reply = client.post(
            f"/api/v1/printers/{printer.id}/speed-profile",
            json={"profile": "sport"},
            headers=operator,
        )

        assert (reply.status_code, reply.json()["detail"]) == (
            409,
            "bambu_developer_mode_off",
        )
        assert emulated.sent("print") == []

    def test_reports_a_command_that_may_have_arrived(
        self, client, operator, printer, tmp_path, monkeypatch
    ):
        with emulated_printer(monkeypatch, tmp_path, acknowledge_only=True) as bambu:
            bambu.sim.start("part.gcode")
            reply = client.post(
                f"/api/v1/printers/{printer.id}/speed-profile",
                json={"profile": "sport"},
                headers=operator,
            )

        assert (reply.status_code, reply.json()["detail"]) == (
            502,
            "bambu_command_outcome_unknown",
        )
        assert len(bambu.sent("print")) == 1

    def test_refuses_a_profile_that_does_not_exist(self, client, operator, printer):
        reply = client.post(
            f"/api/v1/printers/{printer.id}/speed-profile",
            json={"profile": "warp"},
            headers=operator,
        )

        assert reply.status_code == 422


class TestDatabaseConnection:
    @pytest.mark.parametrize(
        ("path", "body", "asked"),
        [
            pytest.param(
                "light", {"light": "chamber", "on": True}, "set_light", id="light"
            ),
            pytest.param(
                "speed-profile", {"profile": "sport"}, "set_speed_profile", id="speed"
            ),
        ],
    )
    def test_holds_no_database_connection_while_the_printer_answers(
        self, client, auth_headers, printer, emulated, monkeypatch, path, body, asked
    ):
        sessions, idle = [], []
        find = printer_controls.get_or_404
        ask = getattr(BambuClient, asked)

        def remember(session, *args):
            sessions.append(session)
            return find(session, *args)

        async def observe(bambu, *args, **kwargs):
            idle.append(not sessions[-1].in_transaction())
            return await ask(bambu, *args, **kwargs)

        monkeypatch.setattr(printer_controls, "get_or_404", remember)
        monkeypatch.setattr(BambuClient, asked, observe)
        client.post(
            f"/api/v1/printers/{printer.id}/{path}", json=body, headers=auth_headers
        )

        assert idle == [True]
