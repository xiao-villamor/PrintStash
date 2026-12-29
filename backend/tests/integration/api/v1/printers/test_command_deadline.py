"""Every printer control answers before a reverse proxy stops waiting.

A proxy that gives up answers in place of PrintStash. The person then sees a gateway
error and cannot tell whether the printer took the command.
"""

from __future__ import annotations

import asyncio

import pytest
from printstash_core.printers.bambu import BambuClient

from app.db.models import PrinterProvider
from app.modules.printing import command_deadline
from app.modules.printing.printer_provider import MoonrakerProvider
from tests.factories import build_printer

SKIPPED = {"name": "cube", "filename": "cube.gcode", "started_at": None}


async def _answers_too_late(*_args: object, **_kwargs: object) -> dict[str, object]:
    await asyncio.sleep(1)
    return {"result": "ok"}


class TestInTime:
    @pytest.mark.parametrize(
        ("path", "body", "method"),
        [
            pytest.param("pause", None, "pause", id="pause"),
            pytest.param("resume", None, "resume", id="resume"),
            pytest.param("cancel", None, "cancel", id="cancel"),
            pytest.param("emergency_stop", None, "emergency_stop", id="emergency-stop"),
            pytest.param(
                "temperature",
                {"heater": "bed", "target": 50},
                "run_gcode",
                id="temperature",
            ),
            pytest.param("home", {}, "home", id="home"),
            pytest.param("jog", {"axis": "x", "distance": 1}, "jog", id="jog"),
            pytest.param("extrude", {"distance": 1}, "extrude", id="extrude"),
            pytest.param("tune", {"control": "fan", "percent": 50}, "tune", id="tune"),
            pytest.param("console", {"command": "M105"}, "run_gcode", id="console"),
            pytest.param("objects/skip", SKIPPED, "skip_object", id="skip-object"),
            pytest.param(
                "bed-mesh/measurement", {"confirmed": True}, "measure_bed", id="bed"
            ),
        ],
    )
    def test_a_moonraker_command_without_an_answer_is_unconfirmed(
        self, client, auth_headers, db_session, monkeypatch, path, body, method
    ):
        monkeypatch.setattr(command_deadline, "COMMAND_DEADLINE_S", 0.05)
        monkeypatch.setattr(MoonrakerProvider, method, _answers_too_late)
        printer = build_printer(db_session, moonraker_url="http://10.0.0.1:7125")

        response = client.post(
            f"/api/v1/printers/{printer.id}/{path}", json=body, headers=auth_headers
        )

        assert (response.status_code, response.json()["detail"]) == (
            502,
            "printer_command_unconfirmed",
        )

    @pytest.mark.parametrize(
        ("path", "body", "method"),
        [
            pytest.param(
                "light", {"light": "chamber", "on": True}, "set_light", id="light"
            ),
            pytest.param(
                "speed-profile", {"profile": "silent"}, "set_speed_profile", id="speed"
            ),
        ],
    )
    def test_a_bambu_control_without_an_answer_is_unconfirmed(
        self, client, auth_headers, db_session, monkeypatch, path, body, method
    ):
        monkeypatch.setattr(command_deadline, "COMMAND_DEADLINE_S", 0.05)
        monkeypatch.setattr(BambuClient, method, _answers_too_late)
        printer = build_printer(
            db_session,
            provider=PrinterProvider.BAMBU_LAN,
            bambu_host="10.0.0.2",
            bambu_serial="01P00A000000001",
            bambu_access_code="12345678",
        )

        response = client.post(
            f"/api/v1/printers/{printer.id}/{path}", json=body, headers=auth_headers
        )

        assert (response.status_code, response.json()["detail"]) == (
            502,
            "printer_command_unconfirmed",
        )

    @pytest.mark.asyncio
    async def test_keeps_a_timeout_that_is_not_the_deadline(self) -> None:
        async def printer_client_timeout() -> None:
            raise TimeoutError("socket")

        with pytest.raises(TimeoutError, match="socket"):
            await command_deadline.in_time(printer_client_timeout())
