"""Someone uploads a sliced file, asks what can print now, and queues the answer.

The facts travel the whole way: a slicer wrote them, ingestion read them, the
free printer's loaded feed is compared with them, and what the list returns is
accepted by the queue as it stands.
"""

from __future__ import annotations

import pytest

from tests.e2e._jobs import completed_job
from tests.factories.printable import build_free_printer
from tests.paths import FIXTURES_DIR, require_fixtures

SLICED = FIXTURES_DIR / "real_prusa_mk4_spatula.gcode"
require_fixtures(SLICED)


class TestPrintNow:
    @pytest.mark.asyncio
    async def test_queues_a_model_found_ready_to_print(
        self, api, superuser_headers, e2e_db
    ):
        printer = build_free_printer(e2e_db, "MK4", machine="MK4IS")
        build_free_printer(e2e_db, "Wrong filament", machine="MK4IS", materials=())
        upload = await api.post(
            "/api/v1/ingest/orca",
            files={"file": (SLICED.name, SLICED.read_bytes(), "text/plain")},
            data={"model_name": "Spatula"},
            headers=superuser_headers,
        )
        await completed_job(api, upload, superuser_headers)

        page = await api.get(
            "/api/v1/models/browse/printable",
            params={"ready_within_s": 1800},
            headers=superuser_headers,
        )
        [found] = page.json()["items"]
        queued = await api.post(
            "/api/v1/fleet/queue",
            headers=superuser_headers,
            json={
                "file_id": found["file_id"],
                "plate_index": found["plate_index"],
                "printer_id": found["printer_id"],
                "strategy": "manual",
            },
        )

        assert found["model"]["name"] == "Spatula"
        assert (found["reasons"], found["estimated_time_s"]) == ([], 1598)
        assert queued.status_code == 201, queued.text
        assert queued.json()["printer_id"] == printer.id
