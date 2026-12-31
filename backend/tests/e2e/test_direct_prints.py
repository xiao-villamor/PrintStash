"""E2E: prints sent from OrcaSlicer to the printer appear on their Model.

The slicer sends its G-code to a Klipper printer and to PrintStash by itself, and the
same path is sliced again with other settings. Each print must end on the revision it
used, also when PrintStash receives the file after the print is over, and when the
printer adds lines to the files it receives.
"""

from __future__ import annotations

import asyncio
import time
from datetime import timedelta

import pytest

from app.core.time import utcnow
from app.db.models import PrinterStatus
from app.db.session import get_session_factory
from app.db.stored_ids import stored_id
from app.modules.printing import history_sync
from tests.e2e._jobs import settle
from tests.factories import build_printer
from tests.fakes.mock_printer import create_app
from tests.fakes.server import start_server

NAME = "bracket_PLA_12m.gcode"
FIRST = (
    b"; first slice\nG28\nG1 X10 E1\n"
    b"; filament used [mm] = 2110.54\n"
    b"; estimated printing time (normal mode) = 24m 0s\n"
)
SECOND = (
    b"; second slice with more walls\nG28\nG1 X10 E1\nG1 X20 E2\n"
    b"; filament used [mm] = 2530.10\n"
    b"; estimated printing time (normal mode) = 30m 12s\n"
)


def _labelled(content: bytes) -> bytes:
    """The file as Moonraker keeps it after naming its objects."""
    return b"EXCLUDE_OBJECT_DEFINE NAME=part\n" + content + b"EXCLUDE_OBJECT_END\n"


async def _print(state, content: bytes) -> None:
    done = len(state.history)
    state.store(NAME, content)
    state.start(NAME)
    deadline = time.monotonic() + 10
    while len(state.history) == done:
        assert time.monotonic() < deadline, "the emulator never finished its print"
        state.status()
        await asyncio.sleep(0.05)


class TestDirectPrints:
    @pytest.mark.parametrize("stored", [bytes, _labelled], ids=["as-sent", "rewritten"])
    @pytest.mark.asyncio
    async def test_each_print_ends_on_the_revision_it_used(
        self, api, superuser_headers, e2e_db, stored
    ) -> None:
        emulator, state = create_app(total_seconds=600.0, print_seconds=0.2)
        server = start_server(emulator)
        try:
            printer = build_printer(
                e2e_db,
                moonraker_url=server.base_url,
                status=PrinterStatus.READY,
                created_at=utcnow() - timedelta(hours=1),
            )

            async def upload(content: bytes) -> None:
                sent = await api.post(
                    "/api/v1/ingest/orca",
                    headers=superuser_headers,
                    files={"file": (NAME, content, "application/octet-stream")},
                    data={"model_name": "Bracket", "source_hash": "a" * 64},
                )
                assert sent.status_code == 202, sent.text
                settle()

            await upload(FIRST)
            for content in (SECOND, FIRST, SECOND):
                await _print(state, stored(content))
            history_sync.request_for(get_session_factory(), stored_id(printer))
            settle()
            await upload(SECOND)

            [model] = (
                await api.get("/api/v1/models", headers=superuser_headers)
            ).json()
            files = (
                await api.get(
                    f"/api/v1/models/{model['id']}", headers=superuser_headers
                )
            ).json()["files"]
            jobs = await api.get(
                f"/api/v1/models/{model['id']}/print-jobs", headers=superuser_headers
            )
        finally:
            server.stop()

        first, second = sorted(row["id"] for row in files)
        assert jobs.status_code == 200, jobs.text
        printed = sorted(jobs.json(), key=lambda job: job["started_at"])
        assert [job["file_id"] for job in printed] == [second, first, second]
        assert {job["state"] for job in printed} == {"completed"}
