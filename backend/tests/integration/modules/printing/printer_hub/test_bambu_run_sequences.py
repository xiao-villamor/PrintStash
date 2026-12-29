"""A Bambu job is recorded as what it was, from the start to the end.

The printer keeps showing the previous job for a while after it accepts the next
one: seconds on a P1S, up to three and a half minutes on an H2D Pro. The new job
is already named in that time, next to the state, progress and error code of the
old one. Reading them together closes a print that has not begun, and the real
print is then recorded as somebody else's.
"""

import asyncio
from datetime import timedelta

import pytest
from printstash_core.printers.bambu import BambuClient
from printstash_core.printers.models import BambuConfig, ProviderError
from sqlmodel import col, select

from app.core.time import utcnow
from app.db.models import PrinterProvider, PrintJob, PrintJobState
from app.modules.printing import printer_hub
from app.modules.printing.printer_hub import PrinterHub
from tests.factories import (
    a_gcode_artifact,
    build_model,
    build_print_job,
    build_printer,
)
from tests.factories.printable import SlicedPlate, build_printable_plates
from tests.fakes.bambu_run import (
    CANCELLED,
    START_FAILED,
    UNREADABLE_FILE,
    BambuRun,
    Reporting,
    SentJob,
)

OLD = SentJob("bracket", "1501", layers=60)
NEW = SentJob("cube", "1742")
FAMILIES = pytest.mark.parametrize("reporting", list(Reporting))


class PrinterWithoutTheFile(BambuClient):
    """Reads reports as usual. The memory card never has the file asked for."""

    def __init__(self):
        super().__init__(BambuConfig("192.0.2.1", "01P00A000000001", "x"))
        self.asked_for = []

    async def download_artifact(self, remote_path, destination, *, max_bytes):
        self.asked_for.append(remote_path)
        raise ProviderError("missing", code="bambu_ftps_not_found")


class Watched:
    """A sent job, the printer it went to and the hub that follows both."""

    def __init__(self, session):
        self._session = session
        self._hub = PrinterHub()
        self.client = PrinterWithoutTheFile()
        self._read = 0
        self.printer = build_printer(session, provider=PrinterProvider.BAMBU_LAN)
        self.old = self._sent(
            OLD,
            PrintJobState.COMPLETED,
            external_subtask_id=OLD.run_id,
            external_task_id=OLD.run_id,
            external_project_id=OLD.run_id,
        )
        self.new = self._sent(NEW, PrintJobState.STARTED)

    def _sent(self, job, state, **recorded):
        return build_print_job(
            self._session,
            a_gcode_artifact(self._session),
            printer=self.printer,
            state=state,
            remote_filename=job.file,
            provider_job_id=job.run_id,
            plate_index=1,
            **recorded,
        )

    def sent(self, ago, *, before="complete", estimate=None):
        """When the new job was sent, and what the printer showed just before."""
        project = build_printable_plates(
            self._session,
            build_model(self._session, "Timed cube"),
            {1: SlicedPlate(seconds=estimate)},
        )
        self.new.file_id, self.new.model_id = project.id, project.model_id
        self.new.start_requested_at = utcnow() - ago
        self.new.last_run_before_start = {
            "state": before,
            "filename": OLD.file,
            "run_id": None,
            "started_at": None,
        }
        self._session.add(self.new)
        self._session.commit()

    async def reconnect(self, printer):
        """Lose the connection and hear only how the printer stands now."""
        assert self.printer.id is not None
        await self._hub._provider_offline(self.printer.id, "lost")
        self.client = PrinterWithoutTheFile()
        self._read = len(printer.reports)
        printer.full()
        return await self.follow(printer)

    async def follow(self, printer):
        """Read what the printer said since last time."""
        assert self.printer.id is not None
        for body in printer.reports[self._read :]:
            status = self.client._normalize_status(body, hold_failure=True)
            await self._hub._handle_status(
                self.printer.id,
                status,
                client=self.client,
                provider=PrinterProvider.BAMBU_LAN,
            )
            await asyncio.gather(*self._hub._capture_tasks.values())
        self._read = len(printer.reports)
        self._session.expire_all()
        return self.new.state

    def others(self):
        known = [self.old.id, self.new.id]
        return self._session.exec(
            select(PrintJob).where(col(PrintJob.id).not_in(known))
        ).all()


@pytest.fixture
def watched(db_session, monkeypatch):
    monkeypatch.setattr(printer_hub, "_JOB_PROGRESS_WRITE_INTERVAL_S", 0)
    return Watched(db_session)


class TestHandleStatus:
    @FAMILIES
    @pytest.mark.parametrize("ended", ["FINISH", "FAILED", "IDLE"])
    @pytest.mark.asyncio
    async def test_plays_a_good_print_from_start_to_end(
        self, watched, reporting, ended
    ):
        printer = BambuRun(reporting, OLD, ended)
        printer.accept(NEW)
        printer.full()
        assert await watched.follow(printer) is PrintJobState.STARTED

        printer.prepare()
        assert await watched.follow(printer) is PrintJobState.PRINTING
        printer.run()
        printer.print_layers(50)
        assert await watched.follow(printer) is PrintJobState.PRINTING
        assert watched.new.progress == 0.5
        printer.finish()

        assert await watched.follow(printer) is PrintJobState.COMPLETED
        assert watched.old.state is PrintJobState.COMPLETED
        assert watched.others() == []

    @pytest.mark.parametrize("ended", ["FINISH", "FAILED", "IDLE"])
    @pytest.mark.asyncio
    async def test_waits_while_the_old_state_carries_the_new_name(self, watched, ended):
        printer = BambuRun(Reporting.EVERYTHING, OLD, ended)
        printer.name_next_job(NEW)
        printer.full()

        assert await watched.follow(printer) is PrintJobState.STARTED
        assert watched.others() == []

        printer.prepare()
        printer.run()
        assert await watched.follow(printer) is PrintJobState.PRINTING

    @pytest.mark.asyncio
    async def test_starts_at_zero_when_the_printer_skips_preparing(self, watched):
        printer = BambuRun(Reporting.EVERYTHING, OLD)
        printer.accept(NEW)
        printer.run_at_once()

        assert await watched.follow(printer) is PrintJobState.PRINTING
        assert watched.new.progress == 0
        assert watched.others() == []

    @FAMILIES
    @pytest.mark.asyncio
    async def test_records_a_print_someone_stopped_as_cancelled(
        self, watched, reporting
    ):
        printer = BambuRun(reporting, OLD)
        printer.accept(NEW)
        printer.prepare()
        printer.run()
        printer.cancel()

        assert await watched.follow(printer) is PrintJobState.CANCELLED

    @FAMILIES
    @pytest.mark.asyncio
    async def test_records_a_file_the_printer_cannot_read_as_failed(
        self, watched, reporting
    ):
        printer = BambuRun(reporting, OLD)
        printer.accept(NEW)
        printer.prepare()
        printer.fail(UNREADABLE_FILE)

        assert await watched.follow(printer) is PrintJobState.FAILED

    @FAMILIES
    @pytest.mark.asyncio
    async def test_never_calls_a_print_that_did_not_run_completed(
        self, watched, reporting
    ):
        printer = BambuRun(reporting, OLD)
        printer.accept(NEW)
        printer.prepare()
        printer.refuse_start()
        printer.full()

        assert await watched.follow(printer) is PrintJobState.FAILED

    @pytest.mark.asyncio
    async def test_a_code_from_the_last_job_does_not_cancel_the_next(self, watched):
        printer = BambuRun(Reporting.EVERYTHING, OLD, "FAILED", CANCELLED)
        printer.accept(NEW)
        printer.prepare()
        printer.run()
        printer.clear_code()
        printer.fail(UNREADABLE_FILE)

        assert await watched.follow(printer) is PrintJobState.FAILED

    @pytest.mark.asyncio
    async def test_an_old_code_found_on_reconnecting_does_not_cancel_the_job(
        self, watched
    ):
        printer = BambuRun(Reporting.EVERYTHING, OLD, "FAILED", CANCELLED)
        printer.accept(NEW)
        printer.prepare()
        printer.run()
        await watched.follow(printer)
        await watched.reconnect(printer)
        printer.clear_code()
        printer.fail(UNREADABLE_FILE)

        assert await watched.follow(printer) is PrintJobState.FAILED

    @FAMILIES
    @pytest.mark.parametrize("ended", ["FAILED", "IDLE"])
    @pytest.mark.asyncio
    async def test_a_start_refused_without_preparing_does_not_stay_open(
        self, watched, reporting, ended
    ):
        printer = BambuRun(reporting, OLD, ended)
        printer.accept(NEW)
        printer.name_next_job(NEW)
        printer.refuse_start()

        assert await watched.follow(printer) is PrintJobState.FAILED

    @pytest.mark.asyncio
    async def test_a_print_of_another_file_is_not_the_job_that_never_began(
        self, watched
    ):
        printer = BambuRun(Reporting.CHANGES, OLD)
        printer.accept(NEW)
        printer.start_naming_only_the_file(SentJob("vase"))
        printer.run()

        assert await watched.follow(printer) is PrintJobState.STARTED

    @FAMILIES
    @pytest.mark.asyncio
    async def test_keeps_one_job_through_a_pause(self, watched, reporting):
        printer = BambuRun(reporting, OLD)
        printer.accept(NEW)
        printer.prepare()
        printer.run()
        printer.pause()
        assert await watched.follow(printer) is PrintJobState.PAUSED
        printer.resume()

        assert await watched.follow(printer) is PrintJobState.PRINTING
        assert watched.others() == []

    @FAMILIES
    @pytest.mark.asyncio
    async def test_a_power_cut_does_not_complete_the_print(self, watched, reporting):
        printer = BambuRun(reporting, OLD)
        printer.accept(NEW)
        printer.prepare()
        printer.run()
        printer.power_cycle()

        assert await watched.follow(printer) is PrintJobState.FAILED

    @FAMILIES
    @pytest.mark.asyncio
    async def test_records_a_slicer_print_without_ids_as_its_own_job(
        self, watched, reporting
    ):
        printer = BambuRun(reporting, OLD)
        printer.accept(SentJob("vase"))
        printer.full()
        await watched.follow(printer)
        assert watched.others() == []

        printer.prepare()
        printer.run()
        assert await watched.follow(printer) is PrintJobState.STARTED
        [external] = watched.others()
        assert external.state is PrintJobState.PRINTING
        printer.finish()
        await watched.follow(printer)

        [external] = watched.others()
        assert external.state is PrintJobState.COMPLETED
        assert watched.old.state is PrintJobState.COMPLETED


class TestReconnectBeforeTheStart:
    """The connection is lost while the old result carries the new name."""

    @pytest.mark.parametrize(
        ("ended", "before"),
        [("FINISH", "complete"), ("FAILED", "error"), ("FAILED", "cancelled")],
    )
    @pytest.mark.asyncio
    async def test_keeps_the_job_open_until_it_begins(self, watched, ended, before):
        watched.sent(timedelta(seconds=210), before=before)
        printer = BambuRun(Reporting.EVERYTHING, OLD, ended)
        printer.accept(NEW)
        printer.name_next_job(NEW)
        await watched.follow(printer)

        assert await watched.reconnect(printer) is PrintJobState.STARTED

        printer.prepare()
        printer.run()
        assert await watched.follow(printer) is PrintJobState.PRINTING
        printer.finish()
        assert await watched.follow(printer) is PrintJobState.COMPLETED
        assert watched.others() == []

    @FAMILIES
    @pytest.mark.parametrize(
        ("ago", "estimate", "state"),
        [
            (timedelta(minutes=29), 3600, PrintJobState.STARTED),
            (timedelta(minutes=31), 3600, PrintJobState.COMPLETED),
            (timedelta(minutes=4), 60, PrintJobState.STARTED),
            (timedelta(minutes=6), None, PrintJobState.COMPLETED),
        ],
    )
    @pytest.mark.asyncio
    async def test_completes_a_job_only_when_there_was_time_to_print_it(
        self, watched, reporting, ago, estimate, state
    ):
        watched.sent(ago, estimate=estimate)
        printer = BambuRun(reporting, NEW)

        assert await watched.reconnect(printer) is state

    @pytest.mark.parametrize(
        ("ago", "before"),
        [(timedelta(minutes=1), "complete"), (timedelta(minutes=6), "error")],
    )
    @FAMILIES
    @pytest.mark.asyncio
    async def test_tells_a_failure_that_cannot_be_the_old_one(
        self, watched, reporting, ago, before
    ):
        watched.sent(ago, before=before, estimate=3600)
        printer = BambuRun(reporting, NEW, "FAILED", UNREADABLE_FILE)

        assert await watched.reconnect(printer) is PrintJobState.FAILED

    @FAMILIES
    @pytest.mark.asyncio
    async def test_never_completes_a_start_refused_meanwhile(self, watched, reporting):
        watched.sent(timedelta(minutes=2))
        printer = BambuRun(reporting, NEW, "FINISH", START_FAILED)

        assert await watched.reconnect(printer) is PrintJobState.FAILED

    @FAMILIES
    @pytest.mark.asyncio
    async def test_completes_at_once_a_job_that_was_seen_printing(
        self, watched, reporting
    ):
        watched.sent(timedelta(minutes=2), estimate=3600)
        printer = BambuRun(reporting, OLD)
        printer.accept(NEW)
        printer.prepare()
        printer.run()
        await watched.follow(printer)
        printer.finish()

        assert await watched.reconnect(printer) is PrintJobState.COMPLETED


class TestCapture:
    @pytest.mark.parametrize(
        ("url", "asked"),
        [
            ("file:///sdcard/cache/vase.gcode.3mf", "/cache/vase.gcode.3mf"),
            ("file:///media/usb0/cache/vase.gcode.3mf", "/cache/vase.gcode.3mf"),
            ("ftp:///cache/vase.gcode.3mf", "ftp:///cache/vase.gcode.3mf"),
            ("ftp://vase.gcode.3mf", "vase.gcode.3mf"),
            ("https://cloud.example/vase?signature=x", "vase.gcode.3mf"),
        ],
    )
    @pytest.mark.asyncio
    async def test_asks_once_for_the_file_of_a_print_started_elsewhere(
        self, watched, url, asked
    ):
        printer = BambuRun(Reporting.CHANGES, OLD)
        printer.accept(SentJob("vase", "1800"), url=url)
        printer.prepare()
        printer.run()
        for percent in (10, 20, 30):
            printer.print_layers(percent)
        await watched.follow(printer)

        assert watched.client.asked_for == [asked]

    @pytest.mark.asyncio
    async def test_never_asks_for_the_file_of_the_previous_print(self, watched):
        printer = BambuRun(Reporting.CHANGES, OLD)
        printer.accept(SentJob("vase", "1800"))
        printer.prepare()
        printer.run()
        printer.finish()
        printer.start_unannounced(SentJob("plate", "1801"))
        await watched.follow(printer)

        assert watched.client.asked_for == [
            "/cache/vase.gcode.3mf",
            "plate.gcode.3mf",
        ]
