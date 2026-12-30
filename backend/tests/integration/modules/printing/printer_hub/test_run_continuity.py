"""Only the observed run may receive a live result, even across rapid reprints."""

from __future__ import annotations

from datetime import timedelta

import pytest
from sqlalchemy import event
from sqlmodel import Session, col, select

from app.core.time import utcnow
from app.db.models import (
    NotificationDelivery,
    NotificationEventType,
    Printer,
    PrinterProvider,
    PrintJob,
    PrintJobState,
    ProductionAttempt,
)
from app.db.models.types import PROVIDER_JOB_DISAPPEARED
from app.db.session import get_session_factory
from app.modules.administration import runtime_config
from app.modules.printing import printer_hub
from app.modules.printing.printer_hub import PrinterHub

FILE = "cube.gcode"
FIRST = "11111111-1111-4111-8111-111111111111"
SECOND = "22222222-2222-4222-8222-222222222222"
START = 1_700_000_000


async def _report(
    hub: PrinterHub,
    printer: Printer,
    state: str,
    filename: str | None = FILE,
    **stats: object,
) -> None:
    assert printer.id is not None
    await hub._handle_status(
        printer.id,
        {"print_stats": {"state": state, "filename": filename, **stats}},
        provider=printer.provider,
    )


def _load_printer_jobs(printer: Printer) -> list[PrintJob]:
    with get_session_factory().session() as session:
        return list(
            session.exec(
                select(PrintJob)
                .where(PrintJob.printer_id == printer.id)
                .order_by(col(PrintJob.id))
            ).all()
        )


def _cancel_from_printstash(
    session: Session, printer: Printer, ago: timedelta = timedelta()
) -> None:
    """Leave the printer's job as the cancel endpoint does once the printer agrees."""
    job = session.exec(select(PrintJob).where(PrintJob.printer_id == printer.id)).one()
    job.state = PrintJobState.CANCELLED
    job.finished_at = utcnow() - ago
    session.add(job)
    session.commit()


@pytest.mark.asyncio
class TestRunContinuity:
    @pytest.mark.parametrize(
        ("state", "outcome"),
        [
            pytest.param("complete", PrintJobState.COMPLETED, id="finished"),
            pytest.param("cancelled", PrintJobState.CANCELLED, id="aborted"),
        ],
    )
    async def test_accepts_matching_nameless_result(
        self, hub, make_printer, state, outcome
    ):
        printer = make_printer(provider=PrinterProvider.ULTIMAKER)
        await _report(hub, printer, "printing", run_id=FIRST)

        await _report(hub, printer, state, None, run_id=FIRST, total_duration=120)

        [job] = _load_printer_jobs(printer)
        assert (job.provider_job_id, job.state, job.actual_duration_s) == (
            FIRST,
            outcome,
            120,
        )

    @pytest.mark.parametrize(
        ("provider", "observed", "terminal"),
        [
            pytest.param(
                PrinterProvider.ULTIMAKER,
                {"run_id": FIRST},
                {"run_id": FIRST},
                id="uuid",
            ),
            pytest.param(
                PrinterProvider.CREALITY_LAN,
                {"run_started_at": START},
                {"run_started_at": START + 2},
                id="rounded-start",
            ),
        ],
    )
    async def test_recovers_identified_result_after_disconnect(
        self, hub, make_printer, provider, observed, terminal
    ):
        printer = make_printer(provider=provider)
        await _report(hub, printer, "printing", **observed)
        [original] = _load_printer_jobs(printer)
        await hub._provider_offline(printer.id, "connection_lost")

        await _report(hub, printer, "complete", **terminal)

        [job] = _load_printer_jobs(printer)
        assert (job.id, job.state) == (original.id, PrintJobState.COMPLETED)

    @pytest.mark.parametrize(
        ("provider", "first", "last", "state"),
        [
            pytest.param(
                PrinterProvider.ULTIMAKER,
                {"run_id": FIRST},
                {"run_id": SECOND},
                "complete",
                id="other-uuid-finished",
            ),
            pytest.param(
                PrinterProvider.ULTIMAKER,
                {"run_id": FIRST},
                {"run_id": SECOND},
                "cancelled",
                id="other-uuid-aborted",
            ),
            pytest.param(
                PrinterProvider.CREALITY_LAN,
                {"run_started_at": START},
                {"run_started_at": START + 60},
                "complete",
                id="other-start",
            ),
        ],
    )
    async def test_ignores_conflicting_nameless_result(
        self, hub, make_printer, provider, first, last, state
    ):
        printer = make_printer(provider=provider)
        await _report(hub, printer, "printing", **first)

        await _report(hub, printer, state, None, **last, total_duration=120)

        [job] = _load_printer_jobs(printer)
        assert job.state is PrintJobState.PRINTING
        assert job.finished_at is None
        assert job.actual_duration_s is None

    @pytest.mark.parametrize(
        ("observed", "terminal"),
        [
            pytest.param(FIRST, None, id="absent-result-identity"),
            pytest.param(None, SECOND, id="absent-observed-identity"),
        ],
    )
    async def test_rejects_nameless_result_without_shared_identity(
        self, hub, make_printer, observed, terminal
    ):
        printer = make_printer(provider=PrinterProvider.ULTIMAKER)
        await _report(hub, printer, "printing", run_id=observed)

        await _report(hub, printer, "complete", None, run_id=terminal)

        [job] = _load_printer_jobs(printer)
        assert job.provider_job_id == observed
        assert job.finished_at is None

    async def test_a_slow_abort_stays_one_print(
        self, hub, make_printer, db_session, monkeypatch
    ):
        monkeypatch.setattr(printer_hub, "_JOB_PROGRESS_WRITE_INTERVAL_S", 0)
        printer = make_printer(provider=PrinterProvider.ULTIMAKER)
        await _report(hub, printer, "printing", run_id=FIRST)
        _cancel_from_printstash(db_session, printer)

        await _report(hub, printer, "printing", run_id=FIRST)
        await _report(hub, printer, "cancelled", run_id=FIRST)

        [job] = _load_printer_jobs(printer)
        assert job.state is PrintJobState.CANCELLED

    async def test_a_run_number_used_again_later_is_another_print(
        self, hub, make_printer, db_session, monkeypatch
    ):
        monkeypatch.setattr(printer_hub, "_JOB_PROGRESS_WRITE_INTERVAL_S", 0)
        printer = make_printer(provider=PrinterProvider.PRUSALINK)
        await _report(hub, printer, "printing", run_id="7")
        _cancel_from_printstash(db_session, printer, ago=timedelta(hours=1))

        await _report(hub, printer, "printing", run_id="7")

        assert sorted(job.state.value for job in _load_printer_jobs(printer)) == [
            "cancelled",
            "printing",
        ]

    async def test_a_print_after_an_abort_is_its_own(
        self, hub, make_printer, db_session, monkeypatch
    ):
        monkeypatch.setattr(printer_hub, "_JOB_PROGRESS_WRITE_INTERVAL_S", 0)
        printer = make_printer(provider=PrinterProvider.ULTIMAKER)
        await _report(hub, printer, "printing", run_id=FIRST)
        _cancel_from_printstash(db_session, printer)

        await _report(hub, printer, "printing", run_id=SECOND)

        assert [
            (job.provider_job_id, job.state) for job in _load_printer_jobs(printer)
        ] == [(FIRST, PrintJobState.CANCELLED), (SECOND, PrintJobState.PRINTING)]

    @pytest.mark.parametrize(
        ("second_id", "second_start"),
        [
            pytest.param("124", START, id="new-id"),
            pytest.param("123", START + 60, id="new-start"),
        ],
    )
    async def test_tracks_rapid_same_file_replacement(
        self, hub, make_printer, monkeypatch, second_id, second_start
    ):
        monkeypatch.setattr(printer_hub, "_JOB_PROGRESS_WRITE_INTERVAL_S", 600)
        printer = make_printer(provider=PrinterProvider.CREALITY_LAN)
        await _report(hub, printer, "printing", run_id="123", run_started_at=START)
        second = {"run_id": second_id, "run_started_at": second_start}

        await _report(hub, printer, "printing", **second)
        live = hub.live_print_observations[printer.id]
        await _report(hub, printer, "complete", **second, filament_used=450)

        original, replacement = _load_printer_jobs(printer)
        assert original.error == PROVIDER_JOB_DISAPPEARED
        assert original.filament_used_mm is None
        assert live.job_id == replacement.id
        assert replacement.provider_job_id == second_id
        assert replacement.state is PrintJobState.COMPLETED
        assert replacement.filament_used_mm == 450

    async def test_anonymous_stop_cannot_cancel_previous_prusa_run(
        self, hub, make_printer, monkeypatch
    ):
        monkeypatch.setattr(printer_hub, "_JOB_PROGRESS_WRITE_INTERVAL_S", 600)
        printer = make_printer(provider=PrinterProvider.PRUSALINK)
        await _report(hub, printer, "printing", run_id="41")
        await _report(hub, printer, "printing", run_id="42")

        await _report(hub, printer, "cancelled", None, run_id=None)

        original = _load_printer_jobs(printer)[0]
        assert original.provider_job_id == "41"
        assert original.finished_at is None
        assert original.state is PrintJobState.PRINTING

    async def test_ignores_superseded_file_result(
        self, hub, make_printer, db_session, make_notification_channel
    ):
        printer = make_printer(provider=PrinterProvider.DUET)
        runtime_config.set_notifications_enabled(db_session, True)
        make_notification_channel(
            events=[
                NotificationEventType.PRINT_COMPLETED,
                NotificationEventType.PRINT_FAILED,
            ],
        )
        await _report(hub, printer, "printing")
        await _report(hub, printer, "printing", "other.gcode")
        await _report(hub, printer, "complete", "other.gcode", print_duration=90)

        await _report(hub, printer, "complete", print_duration=120)

        original, replacement = _load_printer_jobs(printer)
        assert original.error == PROVIDER_JOB_DISAPPEARED
        assert original.state is PrintJobState.FAILED
        assert original.actual_duration_s is None
        assert replacement.state is PrintJobState.COMPLETED
        assert replacement.actual_duration_s == 90
        attempt = db_session.exec(
            select(ProductionAttempt).where(ProductionAttempt.job_id == original.id)
        ).one()
        assert attempt.error == PROVIDER_JOB_DISAPPEARED
        assert attempt.observed_finished_at is None
        assert db_session.exec(
            select(NotificationDelivery.event_type, NotificationDelivery.print_job_id)
        ).all() == [(NotificationEventType.PRINT_COMPLETED, replacement.id)]

    async def test_ignores_unwatched_filename_after_disconnect(self, hub, make_printer):
        printer = make_printer(provider=PrinterProvider.DUET)
        await _report(hub, printer, "printing")
        await hub._provider_offline(printer.id, "connection_lost")

        await _report(hub, printer, "complete", print_duration=120)

        [job] = _load_printer_jobs(printer)
        assert job.finished_at is None
        assert job.actual_duration_s is None

    async def test_replacement_preserves_managed_job(
        self, hub, make_printer, make_print_job, make_file, make_model
    ):
        printer = make_printer(provider=PrinterProvider.CREALITY_LAN)
        managed = make_print_job(
            make_file(make_model(), filename="managed.gcode"),
            printer=printer,
            source="vault",
            state=PrintJobState.PAUSED,
        )

        await _report(hub, printer, "printing")

        previous, current = _load_printer_jobs(printer)
        assert previous.id == managed.id
        assert previous.state is PrintJobState.PAUSED
        assert previous.finished_at is None
        assert current.remote_filename == FILE
        assert current.state is PrintJobState.PRINTING

    async def test_retries_a_superseding_run_after_rollback(
        self, hub, make_printer, monkeypatch
    ):
        monkeypatch.setattr(printer_hub, "_JOB_PROGRESS_WRITE_INTERVAL_S", 600)
        printer = make_printer(provider=PrinterProvider.CREALITY_LAN)
        await _report(hub, printer, "printing", run_id="123")

        def reject_replacement(session: Session) -> None:
            replacement = session.exec(
                select(PrintJob).where(PrintJob.provider_job_id == "124")
            ).first()
            if replacement is not None:
                raise RuntimeError("replacement commit rejected")

        event.listen(Session, "before_commit", reject_replacement)
        try:
            await _report(hub, printer, "printing", run_id="124")
        finally:
            event.remove(Session, "before_commit", reject_replacement)
        [original] = _load_printer_jobs(printer)
        assert original.provider_job_id == "123"
        assert original.state is PrintJobState.PRINTING

        await _report(hub, printer, "printing", run_id="124")

        original, replacement = _load_printer_jobs(printer)
        assert original.error == PROVIDER_JOB_DISAPPEARED
        assert replacement.provider_job_id == "124"
        assert hub.live_print_observations[printer.id].job_id == replacement.id
