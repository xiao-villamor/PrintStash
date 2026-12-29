"""Cancelling at a Bambu printer closes the job as cancelled, not as failed.

A failed job asks for a cause and enters the failure figures of the printer and
the model. A person who changed their mind must not appear there.
"""

import asyncio

import pytest

from app.db.models import PrinterProvider, PrintJobState
from app.modules.printing.printer_hub import PrinterHub
from app.modules.printing.printer_provider import BambuLanProvider
from tests.factories import a_gcode_artifact, build_print_job, build_printer
from tests.fakes.mock_bambu import make_mqtt_factory
from tests.fakes.print_sim import PrintSim

RUN = {"subtask_id": "1742", "gcode_file": "/cache/cube.3mf"}


async def _reported(reports):
    """What the live session makes of each report, in order."""
    factory, _ = make_mqtt_factory(
        PrintSim(total_mm=1, total_seconds=1, print_seconds=1),
        pushall_reports=[{"print": report} for report in reports],
    )
    provider = BambuLanProvider(
        "127.0.0.1", "01P00A000000001", "12345678", mqtt_client_factory=factory
    )
    seen, stop = [], asyncio.Event()

    async def collect(status):
        seen.append(status)
        if len(seen) == len(reports):
            stop.set()

    await asyncio.wait_for(provider.subscribe_status(collect, stop_event=stop), 5)
    return seen


@pytest.fixture
def printing_job(db_session):
    printer = build_printer(db_session, provider=PrinterProvider.BAMBU_LAN)
    return build_print_job(
        db_session,
        a_gcode_artifact(db_session),
        printer=printer,
        state=PrintJobState.PRINTING,
        remote_filename="cube.3mf",
        provider_job_id="1742",
        external_subtask_id="1742",
    )


class TestHandleStatus:
    @pytest.mark.parametrize(
        ("reports", "state"),
        [
            pytest.param(
                [
                    {"gcode_state": "RUNNING", **RUN},
                    {"print_error": 0x0300400C},
                    {"print_error": 0},
                    {"gcode_state": "FAILED", **RUN},
                ],
                PrintJobState.CANCELLED,
                id="cancelled-at-the-printer",
            ),
            pytest.param(
                [
                    {"gcode_state": "RUNNING", **RUN},
                    {"gcode_state": "FAILED", "print_error": 0x03008004, **RUN},
                ],
                PrintJobState.FAILED,
                id="failed",
            ),
        ],
    )
    @pytest.mark.asyncio
    async def test_records_how_the_run_ended(
        self, db_session, printing_job, reports, state
    ):
        hub = PrinterHub()
        for status in await _reported(reports):
            await hub._handle_status(
                printing_job.printer_id, status, provider=PrinterProvider.BAMBU_LAN
            )

        db_session.refresh(printing_job)
        assert printing_job.state is state
