"""Cancelling at a Bambu printer closes the job as cancelled, not as failed.

The code that names the cancellation can come seconds after the failed state.
A failed job asks for a cause and enters the failure figures of the printer and
the model. A person who changed their mind must not appear there.
"""

import asyncio

import pytest
from printstash_core.printers.bambu_run_state import RunEnding
from sqlmodel import select

from app.db.models import (
    NotificationDelivery,
    NotificationEventType,
    PrinterProvider,
    PrintFailure,
    PrintJobState,
)
from app.modules.administration.runtime_config import set_notifications_enabled
from app.modules.printing.printer_provider import BambuLanProvider
from tests.factories import (
    a_gcode_artifact,
    build_notification_channel,
    build_print_job,
    build_printer,
)
from tests.fakes.mock_bambu import make_mqtt_factory
from tests.fakes.print_sim import PrintSim
from tests.fakes.printer_hub import build_hub

RUN = {"subtask_id": "1742", "gcode_file": "/cache/cube.3mf"}

UNEXPLAINED = [
    {"gcode_state": "RUNNING", **RUN},
    {"gcode_state": "FAILED", "print_error": 0, **RUN},
]
LATE_CANCELLATION = [*UNEXPLAINED, {"print_error": 0x0300400C}]


async def _reported(reports):
    """What the live session makes of each report, in order."""
    factory, _ = make_mqtt_factory(
        PrintSim(total_mm=1, total_seconds=1, print_seconds=1),
        pushall_reports=[{"print": report} for report in reports],
    )
    provider = BambuLanProvider(
        "127.0.0.1", "01P00A000000001", "12345678", mqtt_client_factory=factory
    )
    provider._run_ending = RunEnding(grace=0.2)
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
                LATE_CANCELLATION,
                PrintJobState.CANCELLED,
                id="cancellation-named-after-the-failure",
            ),
            pytest.param(
                [
                    {"gcode_state": "RUNNING", **RUN},
                    {"gcode_state": "FAILED", "print_error": 0x03008004, **RUN},
                ],
                PrintJobState.FAILED,
                id="failed",
            ),
            pytest.param(
                UNEXPLAINED,
                PrintJobState.FAILED,
                id="failed-without-a-code",
            ),
            pytest.param(
                [*UNEXPLAINED, {"gcode_state": "FINISH", **RUN}],
                PrintJobState.COMPLETED,
                id="finished-after-a-failure-without-a-code",
            ),
        ],
    )
    @pytest.mark.asyncio
    async def test_records_how_the_run_ended(
        self, db_session, printing_job, reports, state
    ):
        hub = build_hub()
        for status in await _reported(reports):
            await hub._handle_status(
                printing_job.printer_id, status, provider=PrinterProvider.BAMBU_LAN
            )

        db_session.refresh(printing_job)
        assert printing_job.state is state

    @pytest.mark.parametrize(
        ("reports", "error", "categories"),
        [
            pytest.param(UNEXPLAINED, "print_end_unexplained", 0, id="no-code"),
            pytest.param(
                [
                    {"gcode_state": "RUNNING", **RUN},
                    {"gcode_state": "FAILED", "print_error": 0x03008004, **RUN},
                ],
                str(0x03008004),
                1,
                id="its-own-code",
            ),
        ],
    )
    @pytest.mark.asyncio
    async def test_tells_an_unexplained_end_from_a_failure(
        self, db_session, printing_job, reports, error, categories
    ):
        hub = build_hub()
        for status in await _reported(reports):
            await hub._handle_status(
                printing_job.printer_id, status, provider=PrinterProvider.BAMBU_LAN
            )

        db_session.refresh(printing_job)
        assert printing_job.error == error
        assert len(db_session.exec(select(PrintFailure)).all()) == categories

    @pytest.mark.asyncio
    async def test_a_late_cancellation_sends_no_failure_notice(
        self, db_session, printing_job
    ):
        set_notifications_enabled(db_session, True)
        build_notification_channel(
            db_session, events=["print_failed", "print_cancelled"]
        )
        hub = build_hub()

        for status in await _reported(LATE_CANCELLATION):
            await hub._handle_status(
                printing_job.printer_id, status, provider=PrinterProvider.BAMBU_LAN
            )

        sent = db_session.exec(select(NotificationDelivery.event_type)).all()
        assert sent == [NotificationEventType.PRINT_CANCELLED]

    @pytest.mark.parametrize(
        "heard", [1, 2], ids=["cancel-recorded-first", "failure-heard-first"]
    )
    @pytest.mark.asyncio
    async def test_a_cancel_from_printstash_wins_over_the_failure(
        self, client, auth_headers, monkeypatch, db_session, printing_job, heard
    ):
        async def accepted(_provider):
            return {}

        monkeypatch.setattr(BambuLanProvider, "cancel", accepted)
        hub = build_hub()
        statuses = [*await _reported(UNEXPLAINED), {"print_stats": {"state": "error"}}]

        async def tell(told):
            for status in told:
                await hub._handle_status(
                    printing_job.printer_id, status, provider=PrinterProvider.BAMBU_LAN
                )

        await tell(statuses[:heard])
        response = await asyncio.to_thread(
            client.post,
            f"/api/v1/printers/{printing_job.printer_id}/cancel",
            headers=auth_headers,
        )
        await tell(statuses[heard:])

        assert response.status_code == 200, response.text
        db_session.refresh(printing_job)
        assert printing_job.state is PrintJobState.CANCELLED
