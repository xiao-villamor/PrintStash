"""A person skips the part of a Klipper print that came loose, and the rest goes on.

Runs against the Moonraker emulator. Nothing here was tried on a printer.
"""

from __future__ import annotations

import httpx
import pytest

from app.modules.printing.printer_provider import (
    MoonrakerProvider,
    status_from_reply,
)
from tests.factories import build_printer
from tests.fakes.mock_printer import create_app
from tests.fakes.server import start_server

PARTS = [f"Cable clip with a long name, copy {number}" for number in range(1, 61)]


class TestSkipPrintObject:
    @pytest.mark.asyncio
    async def test_skips_the_chosen_part_of_sixty(
        self, api: httpx.AsyncClient, superuser_headers, e2e_db
    ):
        app, state = create_app(total_seconds=600, print_seconds=600, objects=PARTS)
        running = start_server(app)
        try:
            printer = build_printer(
                e2e_db, name="Workbench", moonraker_url=running.base_url
            )
            route = f"/api/v1/printers/{printer.id}/objects"
            state.start("clips.gcode")

            shown = await api.get(route, headers=superuser_headers)
            listed = shown.json()
            chosen = listed["objects"][41]["name"]
            reply = await api.post(
                f"{route}/skip",
                json={
                    "name": chosen,
                    "filename": listed["filename"],
                    "started_at": listed["started_at"],
                },
                headers=superuser_headers,
            )
            after = (await api.get(route, headers=superuser_headers)).json()
            status = status_from_reply(
                await MoonrakerProvider(running.base_url).query_status()
            )

            assert reply.status_code == 200, reply.text
            assert len(listed["objects"]) == 60
            assert chosen == PARTS[41].upper()
            assert [
                entry["name"] for entry in after["objects"] if entry["skipped"]
            ] == [chosen]
            assert status is not None
            assert status["print_objects"] == {"count": 60, "skipped": 1}
            assert state.status()["print_stats"]["state"] == "printing"
        finally:
            running.stop()
