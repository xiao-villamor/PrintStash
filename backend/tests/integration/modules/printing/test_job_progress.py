"""The progress people read for a job is the one its printer page shows."""

from __future__ import annotations

import asyncio

import pytest
from sqlmodel import select

from app.db.models import Printer, PrinterProvider, PrintJob, PrintJobState
from tests.factories import a_gcode_artifact, build_print_job

FILE = "cube.gcode.3mf"


@pytest.fixture
def report(app, make_printer):
    """Let a printer send reports to the running app, one after the other."""
    printer = make_printer(provider=PrinterProvider.BAMBU_LAN)

    def send(*frames: dict[str, dict[str, object]]) -> Printer:
        async def run() -> None:
            for frame in frames:
                await app.state.printer_hub._handle_status(
                    printer.id,
                    frame,
                    provider=printer.provider,
                    printer_version=printer.edit_version,
                    printer_epoch=printer.edit_epoch,
                )

        asyncio.run(run())
        return printer

    return send


def _shown(client, headers, printer: Printer) -> dict[str, list[float]]:
    pages = {
        "queue": "/api/v1/fleet/queue",
        "printer": f"/api/v1/printers/{printer.id}/jobs",
    }
    return {
        name: [row["progress"] for row in client.get(path, headers=headers).json()]
        for name, path in pages.items()
    }


def _printing(progress: float) -> dict[str, dict[str, object]]:
    return {
        "print_stats": {"state": "printing", "filename": FILE},
        "virtual_sdcard": {"progress": progress},
    }


class TestShownProgress:
    def test_follows_the_last_report(self, client, auth_headers, report):
        """The printer sends only changes, so the last one must not be dropped."""
        printer = report(_printing(0.0), {"virtual_sdcard": {"progress": 0.3}})

        fleet = client.get("/api/v1/fleet/summary", headers=auth_headers).json()
        [row] = [r for r in fleet["printers"] if r["printer_id"] == printer.id]
        assert row["progress"] == 0.3
        assert _shown(client, auth_headers, printer) == {
            "queue": [0.3],
            "printer": [0.3],
        }

    def test_keeps_the_recorded_progress_of_an_unreachable_printer(
        self, app, client, auth_headers, report
    ):
        printer = report(_printing(0.4))
        asyncio.run(app.state.printer_hub._provider_offline(printer.id, "lost"))

        assert _shown(client, auth_headers, printer)["queue"] == [0.4]

    def test_another_job_does_not_take_the_live_progress(
        self, client, auth_headers, db_session, report
    ):
        printer = report(_printing(0.0), {"virtual_sdcard": {"progress": 0.3}})
        build_print_job(
            db_session,
            a_gcode_artifact(db_session, "Paused before"),
            printer=printer,
            state=PrintJobState.PAUSED,
            progress=0.7,
        )

        assert sorted(_shown(client, auth_headers, printer)["queue"]) == [0.3, 0.7]

    def test_a_completed_job_is_whole(self, client, auth_headers, report):
        """A printer can report the end before the last percent, or reset it."""
        printer = report(
            _printing(0.5),
            {"print_stats": {"state": "complete"}, "virtual_sdcard": {"progress": 0}},
        )

        assert _shown(client, auth_headers, printer) == {
            "queue": [1.0],
            "printer": [1.0],
        }

    def test_a_job_completed_before_an_update_is_whole(
        self, client, auth_headers, db_session, make_printer
    ):
        printer = make_printer()
        build_print_job(
            db_session,
            a_gcode_artifact(db_session, "Old"),
            printer=printer,
            state=PrintJobState.COMPLETED,
            progress=0.004,
        )

        assert _shown(client, auth_headers, printer) == {
            "queue": [1.0],
            "printer": [1.0],
        }


class TestRecordedProgress:
    def test_a_finished_print_is_stored_whole(self, db_session, report):
        printer = report(
            _printing(0.5),
            {"print_stats": {"state": "complete"}, "virtual_sdcard": {"progress": 0}},
        )

        job = db_session.exec(
            select(PrintJob).where(PrintJob.printer_id == printer.id)
        ).one()
        assert (job.state, job.progress) == (PrintJobState.COMPLETED, 1.0)
