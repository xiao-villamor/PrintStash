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
from app.db.models import (
    OperatorGateState,
    PrinterProvider,
    PrintJob,
    PrintJobState,
    PrintTelemetrySummary,
    ProductionAttempt,
)
from app.modules.printing import printer_hub, run_reconciliation
from app.modules.printing.expenses.attempt_costs import compose_attempt
from app.modules.printing.printer_hub import PrinterHub
from tests.factories import (
    a_gcode_artifact,
    build_model,
    build_print_job,
    build_printer,
)
from tests.factories.analytics import build_print_telemetry_summary
from tests.factories.printable import SlicedPlate, build_printable_plates
from tests.fakes.bambu_run import (
    CANCELLED,
    START_FAILED,
    UNREADABLE_FILE,
    UNRELATED,
    BambuRun,
    Reporting,
    SentJob,
)

OLD = SentJob("bracket", "1501", layers=60)
NEW = SentJob("cube", "1742")
SCREEN = SentJob("vase", "1800")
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
        self.report_taken = asyncio.Event()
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

    async def restart(self, printer):
        """Stop PrintStash and start it again with only what it has recorded."""
        self._hub = PrinterHub()
        self.client = PrinterWithoutTheFile()
        self._read = len(printer.reports)
        printer.full()
        return await self.follow(printer)

    async def lose(self):
        """Lose the connection, as when the printer loses its power."""
        assert self.printer.id is not None
        await self._hub._provider_offline(self.printer.id, "lost")
        self.client = PrinterWithoutTheFile()

    def last_heard(self, job, ago):
        job.updated_at = utcnow() - ago
        self._session.add(job)
        self._session.commit()

    def ended_without_printing(self, state):
        """A job that left the queue, or whose upload never arrived."""
        build_print_job(
            self._session,
            a_gcode_artifact(self._session),
            printer=self.printer,
            state=state,
            remote_filename="plate.gcode.3mf",
            finished_at=utcnow(),
        )

    def change(self, job, **values):
        for name, value in values.items():
            setattr(job, name, value)
        self._session.add(job)
        self._session.commit()

    def answer_for_the_bed(self, job, answer):
        job.operator_gate_state = answer
        self._session.add(job)
        self._session.commit()

    def attempts(self, job):
        return self._session.exec(
            select(ProductionAttempt).where(ProductionAttempt.job_id == job.id)
        ).all()

    async def follow(self, printer):
        """Read what the printer said since last time."""
        assert self.printer.id is not None
        for body in printer.reports[self._read :]:
            status = self.client._normalize_status(body, hold_failure=True)
            self.report_taken.clear()
            await self._hub._handle_status(
                self.printer.id,
                status,
                client=self.client,
                provider=PrinterProvider.BAMBU_LAN,
            )
            self.report_taken.set()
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
    watched = Watched(db_session)
    capture = printer_hub.capture_external_artifact

    async def capture_on_a_free_connection(*args):
        """All threads share this database's one connection, so writes take turns."""
        await watched.report_taken.wait()
        return await capture(*args)

    monkeypatch.setattr(
        printer_hub, "capture_external_artifact", capture_on_a_free_connection
    )
    return watched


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


class TestRefusedAtRest:
    """The printer gives up on an accepted job and never leaves its old state."""

    @FAMILIES
    @pytest.mark.parametrize("code", [START_FAILED, UNREADABLE_FILE])
    @pytest.mark.parametrize(
        ("ended", "old_code"),
        [("FINISH", 0), ("IDLE", 0), ("FAILED", 0), ("FAILED", CANCELLED)],
    )
    @pytest.mark.asyncio
    async def test_fails_the_job_the_printer_gave_up_on(
        self, watched, reporting, ended, old_code, code
    ):
        printer = BambuRun(reporting, OLD, ended, old_code)
        printer.accept(NEW)
        printer.refuse_at_rest(code)
        printer.full()

        assert await watched.follow(printer) is PrintJobState.FAILED
        assert watched.old.state is PrintJobState.COMPLETED
        assert watched.others() == []

    @FAMILIES
    @pytest.mark.asyncio
    async def test_leaves_the_last_print_it_watched_completed(self, watched, reporting):
        printer = BambuRun(reporting, OLD)
        printer.accept(SCREEN)
        printer.prepare()
        printer.run()
        printer.print_layers(50)
        printer.finish()
        printer.accept(NEW)
        printer.refuse_at_rest()
        printer.full()

        assert await watched.follow(printer) is PrintJobState.FAILED
        assert [job.state for job in watched.others()] == [PrintJobState.COMPLETED]

    @pytest.mark.asyncio
    async def test_fails_a_job_already_named_in_the_status(self, watched):
        printer = BambuRun(Reporting.EVERYTHING, OLD)
        printer.accept(NEW)
        printer.name_next_job(NEW)
        printer.refuse_at_rest()

        assert await watched.follow(printer) is PrintJobState.FAILED

    @FAMILIES
    @pytest.mark.asyncio
    async def test_takes_no_position_from_the_old_print(self, watched, reporting):
        printer = BambuRun(reporting, OLD)
        printer.accept(NEW)
        printer.refuse_at_rest()
        await watched.follow(printer)

        assert watched.new.external_current_layer is None
        assert watched.new.progress == 0

    @FAMILIES
    @pytest.mark.asyncio
    async def test_waits_when_the_code_says_nothing_about_the_start(
        self, watched, reporting
    ):
        printer = BambuRun(reporting, OLD)
        printer.accept(NEW)
        printer.refuse_at_rest(UNRELATED)
        assert await watched.follow(printer) is PrintJobState.STARTED

        printer.prepare()
        assert await watched.follow(printer) is PrintJobState.PRINTING

    @FAMILIES
    @pytest.mark.asyncio
    async def test_a_code_from_before_the_start_does_not_fail_it(
        self, watched, reporting
    ):
        printer = BambuRun(reporting, OLD, "FAILED", START_FAILED)
        printer.accept(NEW)
        printer.full()

        assert await watched.follow(printer) is PrintJobState.STARTED


class TestIdsThatComeLate:
    """Nobody announced the print, and its IDs follow some reports later."""

    @FAMILIES
    @pytest.mark.asyncio
    async def test_keeps_one_job_when_the_ids_follow(self, watched, reporting):
        printer = BambuRun(reporting, OLD)
        printer.start_without_ids(SCREEN)
        printer.run()
        await watched.follow(printer)
        printer.print_layers(30)
        printer.name_ids()
        await watched.follow(printer)
        printer.finish()
        await watched.follow(printer)

        [job] = watched.others()
        assert job.state is PrintJobState.COMPLETED
        assert job.external_task_id == SCREEN.run_id

    @pytest.mark.asyncio
    async def test_never_gives_a_nameless_print_the_ids_of_the_last_one(self, watched):
        printer = BambuRun(Reporting.CHANGES, OLD)
        printer.start_naming_only_the_file(SCREEN)
        printer.run()
        await watched.follow(printer)

        [job] = watched.others()
        assert job.external_task_id is None
        assert job.external_display_name is None

    @pytest.mark.asyncio
    async def test_keeps_one_job_when_the_name_follows_too(self, watched):
        printer = BambuRun(Reporting.CHANGES, OLD)
        printer.start_naming_only_the_file(SCREEN)
        printer.run()
        await watched.follow(printer)
        printer.name_ids()
        printer.finish()
        await watched.follow(printer)

        [job] = watched.others()
        assert job.state is PrintJobState.COMPLETED
        assert job.external_display_name == SCREEN.name

    @FAMILIES
    @pytest.mark.asyncio
    async def test_keeps_one_job_when_only_the_ids_are_sent(self, watched, reporting):
        printer = BambuRun(reporting, OLD)
        printer.start_without_ids(SCREEN)
        printer.run()
        await watched.follow(printer)
        printer.change(
            subtask_id=SCREEN.run_id, task_id=SCREEN.run_id, project_id=SCREEN.run_id
        )
        printer.finish()
        await watched.follow(printer)

        [job] = watched.others()
        assert job.state is PrintJobState.COMPLETED
        assert job.remote_filename != SCREEN.run_id

    @FAMILIES
    @pytest.mark.asyncio
    async def test_the_ids_of_an_earlier_print_do_not_split_the_new_one(
        self, watched, reporting
    ):
        printer = BambuRun(reporting, OLD)
        printer.start_unannounced(SCREEN)
        printer.run()
        printer.finish()
        printer.start_without_ids(SCREEN)
        printer.run()
        await watched.follow(printer)
        printer.name_ids()
        printer.finish()
        await watched.follow(printer)

        assert [job.state for job in watched.others()] == [PrintJobState.COMPLETED] * 2

    @pytest.mark.asyncio
    async def test_a_sent_job_takes_its_ids_after_a_restart(self, watched):
        watched.sent(timedelta(seconds=30))
        printer = BambuRun(Reporting.CHANGES, OLD)
        printer.accept(NEW)
        await watched.follow(printer)
        await watched.restart(printer)
        printer.start_naming_only_the_file(NEW)
        printer.run()
        assert await watched.follow(printer) is PrintJobState.PRINTING
        printer.name_ids()
        printer.finish()

        assert await watched.follow(printer) is PrintJobState.COMPLETED
        assert watched.others() == []

    @FAMILIES
    @pytest.mark.parametrize(
        ("away", "jobs"), [(timedelta(minutes=5), 1), (timedelta(hours=3), 2)]
    )
    @pytest.mark.asyncio
    async def test_after_a_lost_connection_only_time_can_join_them(
        self, watched, reporting, away, jobs
    ):
        printer = BambuRun(reporting, OLD)
        printer.start_without_ids(SCREEN)
        printer.run()
        printer.print_layers(50)
        await watched.follow(printer)
        [job] = watched.others()
        await watched.lose()
        watched.last_heard(job, away)
        printer.name_ids()
        printer.full()
        await watched.follow(printer)

        assert len(watched.others()) == jobs


class TestPowerCut:
    """The printer loses its power in the middle of a print."""

    async def _half_printed(self, watched, reporting, job):
        printer = BambuRun(reporting, OLD)
        printer.accept(job)
        printer.prepare()
        printer.run()
        printer.print_layers(50)
        await watched.follow(printer)
        return printer

    def _jobs(self, watched, job):
        return [watched.new] if job is NEW else watched.others()

    @FAMILIES
    @pytest.mark.parametrize("job", [NEW, SCREEN], ids=["sent", "at_the_printer"])
    @pytest.mark.parametrize("restarted", [False, True])
    @pytest.mark.asyncio
    async def test_goes_on_with_the_same_job(self, watched, reporting, job, restarted):
        printer = await self._half_printed(watched, reporting, job)
        printer.power_cycle()
        if restarted:
            await watched.restart(printer)
        await watched.follow(printer)
        [vanished] = self._jobs(watched, job)
        assert vanished.state is PrintJobState.FAILED

        printer.go_on_after_power_cut(20)
        await watched.follow(printer)
        [resumed] = self._jobs(watched, job)
        assert (resumed.state, resumed.error) == (PrintJobState.PRINTING, None)
        assert resumed.finished_at is None
        printer.print_layers(80)
        printer.finish()
        await watched.follow(printer)
        await watched.reconnect(printer)

        [finished] = self._jobs(watched, job)
        assert finished.id == vanished.id
        assert finished.state is PrintJobState.COMPLETED
        assert len(watched.attempts(finished)) == 1
        assert len(watched.others()) == (0 if job is NEW else 1)

    @pytest.mark.parametrize("job", [NEW, SCREEN], ids=["sent", "at_the_printer"])
    @pytest.mark.parametrize("restarted", [False, True])
    @pytest.mark.asyncio
    async def test_goes_on_with_a_job_whose_ids_were_lost(
        self, watched, job, restarted
    ):
        printer = await self._half_printed(watched, Reporting.CHANGES, job)
        printer.power_cycle()
        if restarted:
            await watched.restart(printer)
        printer.go_on_after_power_cut(20, keeps_ids=False)
        printer.print_layers(80)
        printer.finish()
        await watched.follow(printer)
        await watched.reconnect(printer)

        [finished] = self._jobs(watched, job)
        assert finished.state is PrintJobState.COMPLETED
        assert len(watched.others()) == (0 if job is NEW else 1)

    @FAMILIES
    @pytest.mark.parametrize("job", [NEW, SCREEN], ids=["sent", "at_the_printer"])
    @pytest.mark.parametrize("state", ["RUNNING", "PAUSE"])
    @pytest.mark.asyncio
    async def test_goes_on_when_nobody_saw_the_printer_at_rest(
        self, watched, reporting, job, state
    ):
        printer = await self._half_printed(watched, reporting, job)
        printer.go_on_after_power_cut(20, state=state)
        await watched.restart(printer)
        printer.finish()
        await watched.follow(printer)

        [finished] = self._jobs(watched, job)
        assert finished.state is PrintJobState.COMPLETED
        assert len(watched.others()) == (0 if job is NEW else 1)

    @pytest.mark.parametrize(
        ("away", "jobs"), [(timedelta(minutes=5), 1), (timedelta(hours=7), 2)]
    )
    @pytest.mark.asyncio
    async def test_without_ids_only_time_can_join_a_print_nobody_saw_resume(
        self, watched, away, jobs
    ):
        printer = await self._half_printed(watched, Reporting.CHANGES, SCREEN)
        [job] = watched.others()
        await watched.lose()
        watched.last_heard(job, away)
        printer.go_on_after_power_cut(20, keeps_ids=False, state="PAUSE")
        await watched.follow(printer)

        assert len(watched.others()) == jobs

    @FAMILIES
    @pytest.mark.parametrize("job", [NEW, SCREEN], ids=["sent", "at_the_printer"])
    @pytest.mark.asyncio
    async def test_waits_for_a_layer_while_the_printer_heats(
        self, watched, reporting, job
    ):
        printer = await self._half_printed(watched, reporting, job)
        printer.power_cycle()
        printer.prepare()
        printer.run()
        await watched.follow(printer)
        [waiting] = self._jobs(watched, job)
        assert waiting.state is PrintJobState.FAILED
        printer.go_on_after_power_cut(20)
        await watched.follow(printer)

        [resumed] = self._jobs(watched, job)
        assert resumed.state is PrintJobState.PRINTING

    @FAMILIES
    @pytest.mark.parametrize("ids", [SCREEN.run_id, "1801", "0"])
    @pytest.mark.asyncio
    async def test_a_file_printed_again_from_the_start_is_another_job(
        self, watched, reporting, ids
    ):
        printer = await self._half_printed(watched, reporting, SCREEN)
        printer.power_cycle()
        printer.start_unannounced(SentJob(SCREEN.name, ids))
        printer.run()
        for percent in (3, 50, 80):
            printer.print_layers(percent)
        printer.finish()
        await watched.follow(printer)

        assert [job.state for job in watched.others()] == [
            PrintJobState.FAILED,
            PrintJobState.COMPLETED,
        ]

    @pytest.mark.asyncio
    async def test_an_old_layer_left_on_show_does_not_join_two_prints(self, watched):
        printer = await self._half_printed(watched, Reporting.EVERYTHING, SCREEN)
        printer.change(gcode_state="IDLE")
        printer.start_unannounced(SCREEN)
        printer.change(gcode_state="RUNNING")
        printer.run()
        printer.print_layers(3)
        await watched.follow(printer)

        assert len(watched.others()) == 2

    @FAMILIES
    @pytest.mark.asyncio
    async def test_another_file_is_recorded_at_once(self, watched, reporting):
        printer = await self._half_printed(watched, reporting, SCREEN)
        printer.power_cycle()
        printer.start_unannounced(SentJob("plate", "1801"))
        await watched.follow(printer)

        assert len(watched.others()) == 2

    @FAMILIES
    @pytest.mark.asyncio
    async def test_a_cut_in_the_first_layers_proves_nothing(self, watched, reporting):
        printer = BambuRun(reporting, OLD)
        printer.accept(SCREEN)
        printer.prepare()
        printer.run()
        printer.print_layers(5)
        printer.power_cycle()
        printer.go_on_after_power_cut(2)
        await watched.follow(printer)

        assert len(watched.others()) == 2

    @FAMILIES
    @pytest.mark.asyncio
    async def test_a_bed_declared_clear_ends_the_print_for_good(
        self, watched, reporting
    ):
        printer = await self._half_printed(watched, reporting, NEW)
        printer.power_cycle()
        await watched.follow(printer)
        watched.answer_for_the_bed(watched.new, OperatorGateState.RELEASED)
        printer.go_on_after_power_cut(20)

        assert await watched.follow(printer) is PrintJobState.FAILED
        assert len(watched.others()) == 1

    @FAMILIES
    @pytest.mark.asyncio
    async def test_asks_for_the_bed_again_only_when_the_print_ends(
        self, watched, reporting
    ):
        printer = await self._half_printed(watched, reporting, NEW)
        printer.power_cycle()
        await watched.follow(printer)
        watched.answer_for_the_bed(watched.new, OperatorGateState.PENDING)
        printer.go_on_after_power_cut(20)
        await watched.follow(printer)

        assert watched.new.operator_gate_state is OperatorGateState.NOT_REQUIRED

    @FAMILIES
    @pytest.mark.asyncio
    async def test_asks_for_the_bed_after_a_hold_was_lifted(self, watched, reporting):
        watched.change(watched.printer, operator_release_required=True)
        printer = await self._half_printed(watched, reporting, NEW)
        printer.power_cycle()
        await watched.follow(printer)
        watched.answer_for_the_bed(watched.new, OperatorGateState.HELD)
        printer.go_on_after_power_cut(20)
        printer.finish()
        await watched.follow(printer)

        assert watched.new.operator_gate_state is OperatorGateState.PENDING

    @FAMILIES
    @pytest.mark.parametrize("state", [PrintJobState.CANCELLED, PrintJobState.FAILED])
    @pytest.mark.asyncio
    async def test_a_job_that_never_printed_does_not_keep_it_closed(
        self, watched, reporting, state
    ):
        printer = await self._half_printed(watched, reporting, NEW)
        printer.power_cycle()
        await watched.follow(printer)
        watched.ended_without_printing(state)
        printer.go_on_after_power_cut(20)

        assert await watched.follow(printer) is PrintJobState.PRINTING

    @FAMILIES
    @pytest.mark.asyncio
    async def test_another_print_of_the_same_project_is_another_job(
        self, watched, reporting
    ):
        printer = BambuRun(reporting, OLD)
        for run_id in (SCREEN.run_id, "1801"):
            job = SentJob(SCREEN.name, run_id, project="900")
            printer.start_unannounced(job)
            printer.run()
            printer.print_layers(50)
            await watched.restart(printer)
            printer.power_cycle()
            await watched.follow(printer)

        assert [job.external_task_id for job in watched.others()] == ["1800", "1801"]

    @FAMILIES
    @pytest.mark.asyncio
    async def test_shows_the_cost_it_was_started_with_again(self, watched, reporting):
        rates = {
            "currency": "USD",
            "machine_per_hour": 40,
            "material_per_kg": 1000,
            "slicer_seconds": 7200,
            "slicer_grams": 200,
        }
        watched.change(watched.new, production_rates=rates)
        printer = await self._half_printed(watched, reporting, NEW)
        printer.power_cycle()
        await watched.follow(printer)
        printer.go_on_after_power_cut(20)
        await watched.follow(printer)

        assert watched.new.production_cost["machine"] == 80
        assert watched.new.production_cost["material"] == 200

    @FAMILIES
    @pytest.mark.asyncio
    async def test_drops_the_temperatures_of_the_first_part(
        self, watched, reporting, db_session
    ):
        printer = await self._half_printed(watched, reporting, NEW)
        printer.power_cycle()
        await watched.follow(printer)
        build_print_telemetry_summary(db_session, watched.new)
        printer.go_on_after_power_cut(20)
        await watched.follow(printer)

        assert db_session.exec(select(PrintTelemetrySummary)).all() == []

    @FAMILIES
    @pytest.mark.asyncio
    async def test_a_later_print_keeps_the_vanished_one_closed(
        self, watched, reporting
    ):
        printer = await self._half_printed(watched, reporting, SCREEN)
        printer.power_cycle()
        printer.start_unannounced(SentJob("plate", "1801"))
        printer.run()
        printer.finish()
        printer.power_cycle()
        printer.start_unannounced(SCREEN)
        printer.go_on_after_power_cut(20)
        await watched.follow(printer)

        assert len(watched.others()) == 3


class TestTimeOff:
    """A print is charged for the time it printed, not for the time it stood still.

    The printer gives the whole print 40 minutes, so little of it can go unseen.
    """

    RATES = {
        "currency": "USD",
        "machine_per_hour": 40,
        "material_per_kg": None,
        "slicer_seconds": None,
        "slicer_grams": None,
    }

    @pytest.fixture
    def wait(self, monkeypatch):
        """Let time pass between two reports."""
        now = utcnow()

        def pass_time(**time):
            nonlocal now
            now += timedelta(**time)

        monkeypatch.setattr(run_reconciliation, "utcnow", lambda: now)
        return pass_time

    async def _half_printed(self, watched, reporting, wait):
        """Two hours on the printer, and then the connection is lost."""
        watched.change(watched.new, production_rates=self.RATES)
        printer = BambuRun(reporting, OLD)
        printer.accept(NEW)
        printer.prepare()
        printer.run()
        await watched.follow(printer)
        wait(hours=2)
        printer.print_layers(50)
        await watched.follow(printer)
        await watched.lose()
        return printer

    def _charged_hours(self, watched):
        [attempt] = watched.attempts(watched.new)
        charge = compose_attempt(attempt, None, energy_estimated=False)
        machine = watched.new.production_cost["machine"]
        assert float(str(charge.breakdown["machine"])) == pytest.approx(
            machine, abs=0.02
        )
        return machine / self.RATES["machine_per_hour"]

    @FAMILIES
    @pytest.mark.parametrize("ending", ["finish", "cancel"])
    @pytest.mark.asyncio
    async def test_leaves_out_a_power_cut_that_ended_the_job(
        self, watched, reporting, ending, wait
    ):
        printer = await self._half_printed(watched, reporting, wait)
        wait(hours=3)
        printer.power_cycle()
        assert await watched.follow(printer) is PrintJobState.FAILED

        wait(hours=1)
        printer.go_on_after_power_cut(20)
        await watched.follow(printer)
        wait(hours=1)
        getattr(printer, ending)()
        await watched.follow(printer)

        assert self._charged_hours(watched) == pytest.approx(3, abs=0.02)

    @FAMILIES
    @pytest.mark.parametrize("state", ["RUNNING", "PAUSE"])
    @pytest.mark.asyncio
    async def test_leaves_out_a_power_cut_the_job_stayed_open_in(
        self, watched, reporting, state, wait
    ):
        printer = await self._half_printed(watched, reporting, wait)
        wait(hours=3)
        printer.go_on_after_power_cut(20, state=state)
        await watched.follow(printer)
        wait(hours=1)
        printer.finish()
        await watched.follow(printer)

        assert self._charged_hours(watched) == pytest.approx(3, abs=0.02)

    @FAMILIES
    @pytest.mark.asyncio
    async def test_leaves_out_an_outage_after_which_nothing_looks_different(
        self, watched, reporting, wait
    ):
        """The first report repeats the stored progress, name and layer."""
        printer = await self._half_printed(watched, reporting, wait)
        wait(hours=10)
        await watched.reconnect(printer)
        await watched.lose()
        await watched.reconnect(printer)
        wait(hours=1)
        printer.finish()
        await watched.follow(printer)

        assert self._charged_hours(watched) == pytest.approx(3, abs=0.02)

    @FAMILIES
    @pytest.mark.asyncio
    async def test_leaves_out_every_power_cut(self, watched, reporting, wait):
        printer = await self._half_printed(watched, reporting, wait)
        for _ in range(2):
            await watched.lose()
            wait(hours=3)
            printer.power_cycle()
            printer.go_on_after_power_cut(20)
            await watched.follow(printer)
        printer.finish()
        await watched.follow(printer)

        assert self._charged_hours(watched) == pytest.approx(2, abs=0.04)
        assert watched.new.production_cost["estimated"]

    @FAMILIES
    @pytest.mark.asyncio
    async def test_counts_the_part_printed_while_nobody_listened(
        self, watched, reporting, wait
    ):
        """From 50 to 75 percent is 10 minutes, or 20 at the quietest speed."""
        printer = await self._half_printed(watched, reporting, wait)
        wait(minutes=20)
        printer.print_layers(75)
        await watched.reconnect(printer)
        printer.finish()
        await watched.follow(printer)

        assert self._charged_hours(watched) == pytest.approx(2 + 1 / 3, abs=0.001)

    @FAMILIES
    @pytest.mark.parametrize("paused", [True, False], ids=["paused", "no-time-left"])
    @pytest.mark.asyncio
    async def test_keeps_the_whole_time_when_nothing_tells_it_apart(
        self, watched, reporting, paused, wait
    ):
        printer = await self._half_printed(watched, reporting, wait)
        if paused:
            watched.change(watched.new, state=PrintJobState.PAUSED)
        else:
            printer.change(mc_remaining_time=0)
        wait(hours=3)
        await watched.reconnect(printer)
        printer.finish()
        await watched.follow(printer)

        assert self._charged_hours(watched) == pytest.approx(5, abs=0.001)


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
