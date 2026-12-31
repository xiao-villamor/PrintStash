"""The ``printing.history_sync`` Job: runs PrintStash missed still count.

Live tracking records a run only while PrintStash watches the printer. The
history sync Job reads each printer's own history after a cursor, so a run
that started and ended while PrintStash was stopped becomes an attempt.

Intent is a ``printer_history_syncs`` row: the hub requests a read when a
printer connects or a print ends, and every printer is read again after the
resync interval. A printer that refuses to read now (a Centauri Carbon while
printing) is deferred without failing the Job or retrying in a tight loop.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from printstash_core.printers import (
    HistoryPage,
    ProviderError,
    ProviderRun,
    RunOutcome,
)
from sqlmodel import Session, col, select

from app.core.time import utcnow
from app.db.models import (
    JobKind,
    OperatorGateState,
    Printer,
    PrinterHistorySync,
    PrinterProvider,
    PrinterStatus,
    PrintJob,
    PrintJobState,
    RoutingStrategy,
    WorkPriority,
)
from app.db.models.production_attempts import ProductionAttempt
from app.db.models.types import PROVIDER_JOB_DISAPPEARED
from app.db.session import get_session_factory
from app.db.stored_ids import stored_id
from app.modules.printing import fleet, history_sync, history_wait, production_attempts
from app.modules.printing.jobs import DispatchSource
from app.modules.work.contracts import JobOutcome
from app.modules.work.sources import mark_idle
from tests.factories import (
    a_gcode_artifact,
    build_history_sync,
    build_print_job,
    build_printer,
)

SOURCE = history_sync.HistorySyncSource()
ADDED = datetime(2026, 1, 1, 12)


def _pending(session: Session, *, now: datetime | None = None, limit: int = 10):
    return SOURCE.pending(session, now=now or utcnow(), limit=limit)


def _run(start: datetime, *, filename: str = "cube.gcode") -> ProviderRun:
    return ProviderRun(
        filename=filename,
        started_at=start.replace(tzinfo=UTC),
        finished_at=start.replace(tzinfo=UTC) + timedelta(minutes=10),
        outcome=RunOutcome.COMPLETED,
        status="completed",
    )


@dataclass
class _History:
    """A printer's history, served in pages after a cursor."""

    runs: list[ProviderRun] = field(default_factory=list)
    total_runs: int | None = None
    error: Exception | None = None
    asked: list[datetime | None] = field(default_factory=list)

    async def print_history(self, *, since: datetime | None, limit: int) -> HistoryPage:
        self.asked.append(since)
        if self.error is not None:
            raise self.error
        after = [run for run in self.runs if since is None or run.started_at > since]
        return HistoryPage(
            runs=tuple(after[:limit]),
            complete=len(after) <= limit,
            total_runs=self.total_runs,
        )


class _FailsEverySecondRead(_History):
    async def print_history(self, *, since: datetime | None, limit: int) -> HistoryPage:
        page = await super().print_history(since=since, limit=limit)
        if len(self.asked) % 2 == 0:
            raise ProviderError("timed out", code="provider_timeout")
        return page


class _AnswersOnce(_History):
    async def print_history(self, *, since: datetime | None, limit: int) -> HistoryPage:
        page = await super().print_history(since=since, limit=limit)
        if len(self.asked) > 1:
            raise _silence()
        return page


def _silence() -> ProviderError:
    return ProviderError("no answer", code="provider_history_unanswered")


def _requested(session: Session, printer: Printer) -> PrinterHistorySync:
    assert history_sync.request(session, printer)
    session.commit()
    return session.get_one(PrinterHistorySync, printer.id)


def _sync(session: Session, printer: Printer, history: _History):
    assert printer.id is not None
    report = history_sync.sync_printer(printer.id, lambda _printer: history)
    session.expire_all()
    return report


def _attempts(session: Session, printer: Printer) -> list[PrintJob]:
    return list(
        session.exec(
            select(PrintJob)
            .where(PrintJob.printer_id == printer.id)
            .order_by(col(PrintJob.started_at))
        ).all()
    )


@pytest.fixture
def printer(db_session: Session) -> Printer:
    return build_printer(
        db_session, name="Voron", created_at=utcnow() - timedelta(days=1)
    )


class TestRequests:
    def test_a_requested_printer_is_due(self, db_session, printer) -> None:
        _requested(db_session, printer)

        (item,) = _pending(db_session)

        assert (item.subject_key, item.priority) == (
            f"printer/{printer.id}",
            WorkPriority.BACKFILL,
        )
        assert history_sync.printer_id_from_subject(item.subject_key) == printer.id

    def test_a_provider_without_history_is_never_requested(self, db_session) -> None:
        prusa = build_printer(db_session, provider=PrinterProvider.PRUSALINK)

        assert history_sync.request(db_session, prusa) is False
        assert db_session.get(PrinterHistorySync, prusa.id) is None

    def test_an_offline_printer_waits(self, db_session, printer) -> None:
        _requested(db_session, printer)
        printer.status = PrinterStatus.OFFLINE
        db_session.add(printer)
        db_session.commit()

        assert _pending(db_session) == []

    def test_a_read_printer_waits_for_a_new_request(self, db_session, printer) -> None:
        _requested(db_session, printer)
        _sync(db_session, printer, _History())

        assert _pending(db_session) == []

        _requested(db_session, printer)
        assert len(_pending(db_session)) == 1

    def test_every_printer_is_read_again_after_the_interval(
        self, db_session, printer
    ) -> None:
        _requested(db_session, printer)
        _sync(db_session, printer, _History())
        attempted = db_session.get_one(PrinterHistorySync, printer.id).attempted_at
        assert attempted is not None

        # The reconciler's clock is timezone-aware; stored times are naive UTC.
        now = attempted.replace(tzinfo=UTC)
        due = now + history_sync.RESYNC_INTERVAL
        assert SOURCE.next_due(db_session, now=now) == due
        assert SOURCE.next_due(db_session, now=due) is None
        assert len(_pending(db_session, now=due)) == 1

    def test_a_printer_without_a_history_is_asked_again_a_day_later(
        self, db_session, printer
    ) -> None:
        _requested(db_session, printer)
        _sync(db_session, printer, _History(error=_silence()))
        attempted = db_session.get_one(PrinterHistorySync, printer.id).attempted_at
        assert attempted is not None

        now = attempted.replace(tzinfo=UTC)
        due = now + timedelta(days=1)
        assert SOURCE.next_due(db_session, now=now) == due
        assert _pending(db_session, now=due - timedelta(seconds=1)) == []
        assert len(_pending(db_session, now=due)) == 1

    def test_a_printer_without_a_history_does_not_delay_the_others(
        self, db_session, printer
    ) -> None:
        quiet = build_printer(db_session, name="K1C")
        _requested(db_session, quiet)
        _sync(db_session, quiet, _History(error=_silence()))
        _requested(db_session, printer)
        _sync(db_session, printer, _History())
        attempted = db_session.get_one(PrinterHistorySync, printer.id).attempted_at
        silent = db_session.get_one(PrinterHistorySync, quiet.id)
        silent.requested_at = silent.attempted_at = attempted - timedelta(hours=2)
        db_session.add(silent)
        db_session.commit()

        now = attempted.replace(tzinfo=UTC)
        due = now + history_sync.RESYNC_INTERVAL
        assert SOURCE.next_due(db_session, now=now) == due
        (item,) = _pending(db_session, now=due)
        assert item.subject_key == history_sync.subject_key(printer.id)

    def test_a_printer_without_a_history_is_asked_when_requested(
        self, db_session, printer
    ) -> None:
        _requested(db_session, printer)
        _sync(db_session, printer, _History(error=_silence()))

        _requested(db_session, printer)
        assert len(_pending(db_session)) == 1
        run = _run(printer.created_at + timedelta(hours=1))
        report = _sync(db_session, printer, _History(runs=[run]))

        sync = db_session.get_one(PrinterHistorySync, printer.id)
        assert (report.imported, sync.last_error) == (1, None)

    def test_no_room_in_the_lane_reports_nothing(self, db_session, printer) -> None:
        _requested(db_session, printer)

        assert _pending(db_session, limit=0) == []

    def test_rejects_a_subject_of_another_kind(self) -> None:
        with pytest.raises(ValueError, match="printer history subject"):
            history_sync.printer_id_from_subject("model/3")


class TestSync:
    @pytest.fixture
    def watched_ultimaker(self, db_session, make_printer, make_print_job):
        printer = make_printer(provider=PrinterProvider.ULTIMAKER, created_at=ADDED)
        artifact = a_gcode_artifact(db_session, "Cube")
        watched = make_print_job(
            artifact,
            printer=printer,
            state=PrintJobState.FAILED,
            source="external",
            error=PROVIDER_JOB_DISAPPEARED,
            provider_job_id="5504ddbe-b785-4aba-8e98-e18851fe0f09",
            started_at=ADDED,
            finished_at=ADDED + timedelta(minutes=5),
        )
        _requested(db_session, printer)
        old = _run(ADDED - timedelta(minutes=5), filename=artifact.original_filename)
        return printer, watched, replace(old, run_id=watched.provider_job_id)

    @pytest.mark.parametrize(
        ("existing", "cursor"),
        [
            pytest.param([], None, id="first"),
            pytest.param(
                [replace(_run(ADDED + timedelta(hours=1)), run_id="newer")],
                ADDED + timedelta(hours=1),
                id="resuming",
            ),
        ],
    )
    def test_recovers_a_watched_ultimaker_run_before_the_cutoff(
        self, db_session, watched_ultimaker, existing, cursor, monkeypatch
    ) -> None:
        monkeypatch.setattr(history_sync, "PAGE_SIZE", 1)
        monkeypatch.setattr(history_sync, "MAX_PAGES", 1)
        printer, watched, old = watched_ultimaker
        history = _History([replace(old, run_id="other"), *existing])
        first = _sync(db_session, printer, history)
        assert first.imported == len(existing)
        history.runs.insert(1, old)

        report = _sync(db_session, printer, history)
        again = _sync(db_session, printer, history)

        assert (report.updated, report.imported, report.error) == (1, 0, None)
        assert (watched.state, watched.error) == (PrintJobState.COMPLETED, None)
        assert len(_attempts(db_session, printer)) == 1 + len(existing)
        sync = db_session.get_one(PrinterHistorySync, printer.id)
        assert sync.cursor == cursor
        assert (again.read, again.updated, again.imported) == (0, 0, 0)

    def test_reconciles_a_retained_ultimaker_attempt(
        self, db_session, watched_ultimaker
    ) -> None:
        printer, watched, old = watched_ultimaker
        production_attempts.record(db_session, watched)
        db_session.commit()
        db_session.delete(watched)
        db_session.commit()

        report = _sync(db_session, printer, _History([old]))

        assert (report.updated, report.imported, report.error) == (1, 0, None)
        assert _attempts(db_session, printer) == []
        attempt = db_session.exec(select(ProductionAttempt)).one()
        assert (attempt.provider_job_id, attempt.state, attempt.error) == (
            old.run_id,
            PrintJobState.COMPLETED,
            None,
        )

    def test_stops_an_oversized_recovery_without_advancing(
        self, db_session, watched_ultimaker, monkeypatch
    ) -> None:
        monkeypatch.setattr(history_sync, "MAX_RECOVERY_RUNS", 1)
        monkeypatch.setattr(history_sync, "PAGE_SIZE", 1)
        printer, watched, old = watched_ultimaker
        history = _History([replace(old, run_id="other"), old])

        report = _sync(db_session, printer, history)

        assert report.error == "provider_history_incomplete"
        assert db_session.get_one(PrinterHistorySync, printer.id).cursor is None
        assert watched.error == PROVIDER_JOB_DISAPPEARED
        assert _pending(db_session) == []

    def test_late_tied_run_survives_job_continuation(
        self, db_session, printer, monkeypatch
    ) -> None:
        monkeypatch.setattr(history_sync, "PAGE_SIZE", 1)
        monkeypatch.setattr(history_sync, "MAX_PAGES", 1)
        start = printer.created_at + timedelta(hours=1)
        a, b, c = [replace(_run(start), run_id=key) for key in "ABC"]
        later = replace(_run(start + timedelta(hours=1)), run_id="D")
        _requested(db_session, printer)
        assert _sync(db_session, printer, _History([b])).complete
        history = _History([a, b, c, later])

        reports = [_sync(db_session, printer, history) for _ in range(4)]

        assert [r.imported for r in reports] == [1, 1, 1, 0]
        assert [r.read for r in reports] == [1, 1, 1, 0]
        assert reports[-1].complete
        assert _pending(db_session) == []
        assert sorted(
            job.provider_job_id for job in _attempts(db_session, printer)
        ) == list("ABCD")

    def test_first_read_starts_when_the_printer_was_added(
        self, db_session, printer
    ) -> None:
        _requested(db_session, printer)
        history = _History()

        _sync(db_session, printer, history)

        assert history.asked == [printer.created_at.replace(tzinfo=UTC)]

    def test_records_missed_runs_after_the_cursor(self, db_session, printer) -> None:
        artifact = a_gcode_artifact(db_session, "Cube")
        start = printer.created_at + timedelta(hours=1)
        _requested(db_session, printer)
        history = _History(
            runs=[
                _run(start, filename=artifact.original_filename),
                _run(start + timedelta(hours=1), filename="elsewhere.gcode"),
            ]
        )

        report = _sync(db_session, printer, history)

        sync = db_session.get_one(PrinterHistorySync, printer.id)
        assert (report.read, report.imported, report.error) == (2, 2, None)
        assert sync.cursor == start + timedelta(hours=1)
        assert sync.synced_at == sync.attempted_at
        assert [
            job.file_id == artifact.id for job in _attempts(db_session, printer)
        ] == [
            True,
            False,
        ]

        _requested(db_session, printer)
        again = _sync(db_session, printer, history)

        assert (again.read, again.imported) == (0, 0)
        assert history.asked[-1] == (start + timedelta(hours=1)).replace(tzinfo=UTC)

    def test_a_clock_running_ahead_hides_no_later_run(
        self, db_session, printer
    ) -> None:
        _requested(db_session, printer)
        ahead = _run(utcnow() + timedelta(days=30), filename="ahead.gcode")
        history = _History(runs=[ahead])
        _sync(db_session, printer, history)
        sync = db_session.get_one(PrinterHistorySync, printer.id)
        assert sync.cursor == printer.created_at

        corrected = _run(utcnow() + timedelta(minutes=1), filename="corrected.gcode")
        history.runs.insert(0, corrected)
        again = _sync(db_session, printer, history)

        assert (again.imported, again.error) == (1, None)
        assert [job.remote_filename for job in _attempts(db_session, printer)] == [
            "corrected.gcode",
            "ahead.gcode",
        ]

    def test_a_clock_running_ahead_keeps_the_print_under_way(
        self, db_session, printer
    ) -> None:
        _requested(db_session, printer)
        history = _History(runs=[_run(utcnow() + timedelta(days=30))])
        under_way = _run(utcnow() - timedelta(minutes=10), filename="under-way.gcode")
        _sync(db_session, printer, history)

        history.runs.insert(0, under_way)
        report = _sync(db_session, printer, history)

        assert report.imported == 1

    def test_a_position_left_in_the_future_is_given_up(
        self, db_session, printer
    ) -> None:
        sync = _requested(db_session, printer)
        sync.cursor = utcnow() + timedelta(days=30)
        db_session.add(sync)
        db_session.commit()
        hidden = _run(utcnow() - timedelta(hours=1), filename="hidden.gcode")
        history = _History(runs=[hidden])

        reports = [_sync(db_session, printer, history) for _ in range(3)]

        assert [report.read for report in reports] == [0, 1, 0]
        assert [job.remote_filename for job in _attempts(db_session, printer)] == [
            "hidden.gcode"
        ]

    def test_a_backlog_dated_ahead_advances_through_failed_reads(
        self, db_session, printer, monkeypatch
    ) -> None:
        monkeypatch.setattr(history_sync, "PAGE_SIZE", 1)
        _requested(db_session, printer)
        start = utcnow() + timedelta(days=30)
        history = _FailsEverySecondRead(
            runs=[
                replace(_run(start + timedelta(hours=hour)), run_id=f"{hour}")
                for hour in range(3)
            ]
        )

        for _ in range(3):
            _sync(db_session, printer, history)

        assert len(_attempts(db_session, printer)) == 3

    def test_a_long_backlog_dated_ahead_ends(
        self, db_session, printer, monkeypatch
    ) -> None:
        monkeypatch.setattr(history_sync, "PAGE_SIZE", 1)
        monkeypatch.setattr(history_sync, "MAX_PAGES", 1)
        _requested(db_session, printer)
        start = utcnow() + timedelta(days=30)
        history = _History(runs=[_run(start + timedelta(hours=h)) for h in range(3)])

        reports = [_sync(db_session, printer, history) for _ in range(3)]

        assert [report.imported for report in reports] == [1, 1, 1]
        assert reports[-1].complete
        assert _pending(db_session) == []

    def test_a_long_backlog_continues_in_the_next_job(
        self, db_session, printer, monkeypatch
    ) -> None:
        monkeypatch.setattr(history_sync, "PAGE_SIZE", 1)
        monkeypatch.setattr(history_sync, "MAX_PAGES", 2)
        start = printer.created_at + timedelta(hours=1)
        _requested(db_session, printer)
        history = _History(
            runs=[_run(start + timedelta(hours=hour)) for hour in range(3)]
        )

        report = _sync(db_session, printer, history)

        assert (report.read, report.complete) == (2, False)
        # Requested again, so the source picks it up without waiting.
        assert len(_pending(db_session)) == 1

        _sync(db_session, printer, history)
        assert len(_attempts(db_session, printer)) == 3
        assert _pending(db_session) == []

    def test_reports_runs_the_printer_counted_but_never_listed(
        self, db_session, printer
    ) -> None:
        _requested(db_session, printer)
        history = _History(
            runs=[_run(printer.created_at + timedelta(hours=1))], total_runs=5
        )

        report = _sync(db_session, printer, history)

        assert (report.printer_total_runs, report.recorded_runs) == (5, 1)
        assert (
            db_session.get_one(PrinterHistorySync, printer.id).printer_total_runs == 5
        )

    def test_a_failed_read_keeps_what_it_recorded(self, db_session, printer) -> None:
        _requested(db_session, printer)
        history = _History(error=ProviderError("timed out", code="provider_timeout"))

        report = _sync(db_session, printer, history)

        sync = db_session.get_one(PrinterHistorySync, printer.id)
        assert report.error == "provider_timeout"
        assert (sync.last_error, sync.synced_at, sync.cursor) == (
            "provider_timeout",
            None,
            None,
        )
        # Not read again until a new request or the interval.
        assert _pending(db_session) == []

    def test_silence_from_the_first_read_means_no_history(
        self, db_session, printer
    ) -> None:
        _requested(db_session, printer)

        report = _sync(db_session, printer, _History(error=_silence()))

        sync = db_session.get_one(PrinterHistorySync, printer.id)
        assert report.error == sync.last_error == "history_unsupported"
        assert sync.attempted_at is not None
        assert (sync.synced_at, sync.cursor) == (None, None)

    def test_silence_after_an_answer_is_an_error(self, db_session, printer) -> None:
        run = _run(printer.created_at + timedelta(hours=1))
        _requested(db_session, printer)
        _sync(db_session, printer, _History(runs=[run]))
        before = db_session.get_one(PrinterHistorySync, printer.id)
        read_at, cursor = before.synced_at, before.cursor

        report = _sync(db_session, printer, _History(error=_silence()))

        sync = db_session.get_one(PrinterHistorySync, printer.id)
        assert report.error == sync.last_error == "provider_history_unanswered"
        assert (sync.synced_at, sync.cursor) == (read_at, cursor)

    def test_silence_after_the_first_page_is_an_error(
        self, db_session, printer, monkeypatch
    ) -> None:
        monkeypatch.setattr(history_sync, "PAGE_SIZE", 1)
        start = printer.created_at + timedelta(hours=1)
        _requested(db_session, printer)
        history = _AnswersOnce(
            runs=[
                replace(_run(start + timedelta(hours=hour)), run_id=f"{hour}")
                for hour in range(2)
            ]
        )

        reports = [_sync(db_session, printer, history) for _ in range(2)]

        assert [report.error for report in reports] == [
            "provider_history_unanswered",
            "provider_history_unanswered",
        ]
        sync = db_session.get_one(PrinterHistorySync, printer.id)
        assert (sync.synced_at, sync.cursor) == (None, start)

    def test_an_unexpected_failure_is_recorded_not_raised(
        self, db_session, printer
    ) -> None:
        _requested(db_session, printer)

        report = _sync(db_session, printer, _History(error=RuntimeError("bug")))

        assert report.error == "history_read_failed"

    def test_a_trashed_printer_is_gone(self, db_session, printer) -> None:
        _requested(db_session, printer)
        printer.deleted_at = utcnow()
        db_session.add(printer)
        db_session.commit()

        assert _sync(db_session, printer, _History()).error == "printer_gone"


@dataclass
class _Context:
    subject_key: str
    fields: dict[str, Any] = field(default_factory=dict)
    outcome: JobOutcome | None = None

    def update(self, **fields: Any) -> None:
        self.fields.update(fields)

    def finish(self, outcome: JobOutcome, **fields: Any) -> None:
        self.outcome = outcome
        self.fields.update(fields)


class TestStep:
    def test_a_busy_printer_is_deferred_without_failing(
        self, db_session, printer
    ) -> None:
        _requested(db_session, printer)
        busy = _History(
            error=ProviderError("printing", code="provider_busy"),
        )
        ctx = _Context(subject_key=history_sync.subject_key(printer.id))

        history_sync.run_step(ctx, lambda _printer: busy)  # type: ignore[arg-type]

        assert ctx.outcome is None
        assert ctx.fields["result"]["error"] == "provider_busy"

    def test_a_printer_without_a_history_does_not_fail_the_job(
        self, db_session, printer
    ) -> None:
        _requested(db_session, printer)
        ctx: Any = _Context(subject_key=history_sync.subject_key(printer.id))

        history_sync.run_step(
            ctx,
            lambda _printer: _History(error=_silence()),
        )

        assert ctx.outcome is None
        assert ctx.fields["result"]["error"] == "history_unsupported"

    @pytest.mark.parametrize(
        "code",
        ["provider_timeout", "provider_transport_error", "provider_invalid_response"],
    )
    def test_a_first_read_that_breaks_fails_the_job(
        self, db_session, printer, code
    ) -> None:
        _requested(db_session, printer)
        ctx: Any = _Context(subject_key=history_sync.subject_key(printer.id))

        history_sync.run_step(
            ctx,
            lambda _printer: _History(error=ProviderError("broken", code=code)),
        )

        assert (ctx.outcome, ctx.fields["error"]) == (JobOutcome.FAILED, code)

    def test_an_unreachable_printer_fails_the_job(self, db_session, printer) -> None:
        _requested(db_session, printer)
        down = _History(error=ProviderError("refused", code="provider_unreachable"))
        ctx = _Context(subject_key=history_sync.subject_key(printer.id))

        history_sync.run_step(ctx, lambda _printer: down)  # type: ignore[arg-type]

        assert ctx.outcome is JobOutcome.FAILED
        assert ctx.fields["error"] == "provider_unreachable"

    def test_reports_what_it_read(self, db_session, printer) -> None:
        _requested(db_session, printer)
        ctx = _Context(subject_key=history_sync.subject_key(printer.id))

        history_sync.run_step(
            ctx,  # type: ignore[arg-type]
            lambda _printer: _History(
                runs=[_run(printer.created_at + timedelta(hours=1))], total_runs=1
            ),
        )

        assert ctx.outcome is None
        assert ctx.fields["result"] == {
            "runs_read": 1,
            "runs_imported": 1,
            "attempts_updated": 0,
            "printer_total_runs": 1,
            "recorded_runs": 1,
            "complete": True,
            "error": None,
        }


class TestQueueWaitsForTheRead:
    """A printer says it is ready before its history says what lies on its bed."""

    @pytest.fixture
    def printer(self, db_session: Session) -> Printer:
        return build_printer(
            db_session,
            status=PrinterStatus.READY,
            operator_release_required=True,
            created_at=utcnow() - timedelta(days=1),
        )

    @staticmethod
    def _takes_work(session: Session, printer: Printer) -> bool:
        session.expire_all()
        return fleet.printers_ready_for_work(session, [stored_id(printer)]) == [printer]

    def test_until_the_read_ends(self, db_session, printer) -> None:
        history_wait.mark_unread(get_session_factory(), stored_id(printer))
        assert not self._takes_work(db_session, printer)

        _sync(db_session, printer, _History())

        assert self._takes_work(db_session, printer)

    @pytest.mark.parametrize(
        "error",
        [
            pytest.param(ProviderError("no", code="provider_timeout"), id="refused"),
            pytest.param(RuntimeError("bug"), id="crashed"),
        ],
    )
    def test_a_read_that_fails_ends_the_wait(self, db_session, printer, error) -> None:
        history_wait.mark_unread(get_session_factory(), stored_id(printer))

        _sync(db_session, printer, _History(error=error))

        assert self._takes_work(db_session, printer)

    @pytest.mark.parametrize(
        ("waited", "takes_work"),
        [
            pytest.param(history_wait.READ_WAIT - timedelta(seconds=5), False, id="in"),
            pytest.param(history_wait.READ_WAIT, True, id="over"),
        ],
    )
    def test_a_read_that_never_ends_blocks_it_only_so_long(
        self, db_session, printer, waited, takes_work
    ) -> None:
        build_history_sync(
            db_session,
            printer,
            requested_at=utcnow() - waited,
            attempted_at=None,
            synced_at=None,
        )

        assert self._takes_work(db_session, printer) is takes_work

    def test_a_read_that_began_before_the_mark_does_not_answer_it(
        self, db_session, printer
    ) -> None:
        class ReconnectsMeanwhile(_History):
            async def print_history(self, *, since, limit):
                history_wait.mark_unread(get_session_factory(), stored_id(printer))
                return await super().print_history(since=since, limit=limit)

        history_wait.mark_unread(get_session_factory(), stored_id(printer))

        _sync(db_session, printer, ReconnectsMeanwhile())

        assert not self._takes_work(db_session, printer)
        assert len(_pending(db_session)) == 1

    def test_a_long_backlog_keeps_it_waiting_to_the_end(
        self, db_session, printer, monkeypatch
    ) -> None:
        monkeypatch.setattr(history_sync, "PAGE_SIZE", 1)
        monkeypatch.setattr(history_sync, "MAX_PAGES", 1)
        start = printer.created_at + timedelta(hours=1)
        history = _History([_run(start), _run(start + timedelta(hours=1))])
        history_wait.mark_unread(get_session_factory(), stored_id(printer))

        assert not _sync(db_session, printer, history).complete
        printer_jobs = _attempts(db_session, printer)
        assert [job.operator_gate_state for job in printer_jobs] == [
            OperatorGateState.PENDING
        ]
        sync = db_session.get_one(PrinterHistorySync, printer.id)
        assert (sync.attempted_at, sync.synced_at) == (None, None)

        assert _sync(db_session, printer, history).complete
        assert [job.operator_gate_state for job in _attempts(db_session, printer)] == [
            OperatorGateState.NOT_REQUIRED,
            OperatorGateState.PENDING,
        ]
        db_session.refresh(sync)
        assert sync.synced_at == sync.attempted_at is not None

    def test_the_end_of_a_watched_print_makes_it_wait_for_nothing(
        self, db_session, printer
    ) -> None:
        build_history_sync(db_session, printer)

        _requested(db_session, printer)

        assert self._takes_work(db_session, printer)

    @pytest.mark.parametrize(
        "overrides",
        [
            pytest.param({"operator_release_required": False}, id="setting-off"),
            pytest.param(
                {
                    "operator_release_required": True,
                    "provider": PrinterProvider.PRUSALINK,
                },
                id="keeps-no-history",
            ),
        ],
    )
    def test_other_printers_never_wait(self, db_session, overrides) -> None:
        printer = build_printer(db_session, status=PrinterStatus.READY, **overrides)

        history_wait.mark_unread(get_session_factory(), stored_id(printer))

        assert self._takes_work(db_session, printer)
        assert db_session.get(PrinterHistorySync, printer.id) is None

    def test_starting_marks_only_printers_that_wait_for_their_bed(
        self, db_session, printer
    ) -> None:
        free = build_printer(db_session, name="Free", status=PrinterStatus.READY)
        for each in (printer, free):
            build_history_sync(db_session, each)

        history_wait.mark_all_unread()

        assert not self._takes_work(db_session, printer)
        assert self._takes_work(db_session, free)
        assert [item.subject_key for item in _pending(db_session)] == [
            f"printer/{printer.id}"
        ]

    def test_starting_marks_a_printer_whose_history_was_never_read(
        self, db_session, printer
    ) -> None:
        history_wait.mark_all_unread()

        assert not self._takes_work(db_session, printer)
        assert len(_pending(db_session)) == 1

    def test_a_bed_that_waits_for_its_release_keeps_saying_so(
        self, db_session, printer
    ) -> None:
        artifact = a_gcode_artifact(db_session, "Cube")
        build_print_job(
            db_session,
            artifact,
            printer=printer,
            state=PrintJobState.COMPLETED,
            finished_at=utcnow(),
            operator_gate_state=OperatorGateState.PENDING,
        )
        history_wait.mark_unread(get_session_factory(), stored_id(printer))

        _printer, reason = fleet.choose_printer(
            db_session,
            RoutingStrategy.MANUAL,
            printer.id,
            snapshot=fleet.build_routing_snapshot(db_session, {stored_id(artifact)}),
            file_id=artifact.id,
        )

        assert reason == "bed_release_required"

    def test_the_end_of_the_read_wakes_the_queue(self, db_session, printer) -> None:
        build_print_job(
            db_session, a_gcode_artifact(db_session, "Cube"), printer=printer
        )
        history_wait.mark_unread(get_session_factory(), stored_id(printer))
        mark_idle(JobKind.PRINTING_DISPATCH, seconds=30)
        assert DispatchSource().pending(db_session, now=utcnow(), limit=1) == []

        _sync(db_session, printer, _History())

        assert len(DispatchSource().pending(db_session, now=utcnow(), limit=1)) == 1


class TestBedAfterAClockRanAhead:
    """A run dated ahead comes back in every read until its date has passed."""

    @pytest.fixture
    def printer(self, db_session: Session) -> Printer:
        return build_printer(
            db_session,
            status=PrinterStatus.READY,
            operator_release_required=True,
            created_at=utcnow() - timedelta(days=60),
        )

    @staticmethod
    def _gates(session: Session, printer: Printer) -> dict[str, OperatorGateState]:
        return {
            job.remote_filename: job.operator_gate_state
            for job in _attempts(session, printer)
        }

    @staticmethod
    def _answer(session: Session, printer: Printer, answer: OperatorGateState) -> None:
        [job] = _attempts(session, printer)
        job.operator_gate_state = answer
        if answer is OperatorGateState.RELEASED:
            job.operator_decided_at = utcnow() - timedelta(hours=1)
        session.add(job)
        session.commit()

    @pytest.fixture
    def ahead(self, db_session, printer) -> _History:
        """The history of a printer whose only run is dated a month ahead."""
        _requested(db_session, printer)
        history = _History([_run(utcnow() + timedelta(days=30), filename="ahead")])
        _sync(db_session, printer, history)
        assert self._gates(db_session, printer) == {"ahead": OperatorGateState.PENDING}
        return history

    @pytest.mark.parametrize(
        ("answer", "left"),
        [
            (OperatorGateState.RELEASED, OperatorGateState.RELEASED),
            (OperatorGateState.PENDING, OperatorGateState.NOT_REQUIRED),
        ],
    )
    def test_a_run_dated_right_after_it_holds_the_bed(
        self, db_session, printer, ahead, answer, left
    ) -> None:
        self._answer(db_session, printer, answer)
        ahead.runs.insert(0, _run(utcnow() - timedelta(minutes=15), filename="right"))

        for _ in range(3):
            _sync(db_session, printer, ahead)

            assert self._gates(db_session, printer) == {
                "right": OperatorGateState.PENDING,
                "ahead": left,
            }

    def test_a_release_after_the_clock_was_corrected_is_not_asked_again(
        self, db_session, printer, ahead
    ) -> None:
        ahead.runs.insert(0, _run(utcnow() - timedelta(minutes=15), filename="right"))
        _sync(db_session, printer, ahead)
        [right] = [
            job
            for job in _attempts(db_session, printer)
            if job.remote_filename == "right"
        ]
        right.operator_gate_state = OperatorGateState.RELEASED
        right.operator_decided_at = right.updated_at = utcnow()
        db_session.add(right)
        db_session.commit()

        for _ in range(2):
            _sync(db_session, printer, ahead)

            assert self._gates(db_session, printer) == {
                "right": OperatorGateState.RELEASED,
                "ahead": OperatorGateState.NOT_REQUIRED,
            }

    def test_a_purged_run_dated_ahead_takes_no_hold(
        self, db_session, printer, ahead
    ) -> None:
        [purged] = _attempts(db_session, printer)
        db_session.delete(purged)
        db_session.commit()
        ahead.runs.insert(0, _run(utcnow() - timedelta(minutes=15), filename="right"))

        for _ in range(2):
            _sync(db_session, printer, ahead)

            assert self._gates(db_session, printer) == {
                "right": OperatorGateState.PENDING
            }

    def test_a_print_watched_since_replaces_a_run_whatever_its_date(
        self, db_session, printer
    ) -> None:
        """A clock a few minutes ahead dates only the last print in the future."""
        build_history_sync(db_session, printer, synced_at=utcnow() - timedelta(hours=5))
        started = utcnow() - timedelta(minutes=4)
        build_print_job(
            db_session,
            a_gcode_artifact(db_session, "Cube"),
            printer=printer,
            source="external",
            remote_filename="watched",
            state=PrintJobState.COMPLETED,
            started_at=started,
            provider_started_at=utcnow() + timedelta(minutes=6),
            finished_at=started + timedelta(minutes=3),
            operator_gate_state=OperatorGateState.PENDING,
        )
        missed = _run(utcnow() - timedelta(hours=1), filename="missed")

        _sync(db_session, printer, _History([missed]))

        assert self._gates(db_session, printer) == {
            "missed": OperatorGateState.NOT_REQUIRED,
            "watched": OperatorGateState.PENDING,
        }

    def test_a_print_seen_ending_keeps_its_hold(
        self, db_session, printer, ahead
    ) -> None:
        self._answer(db_session, printer, OperatorGateState.RELEASED)
        started = utcnow() - timedelta(minutes=15)
        seen = _run(started, filename="seen")
        build_print_job(
            db_session,
            a_gcode_artifact(db_session, "Cube"),
            printer=printer,
            source="external",
            remote_filename="seen",
            state=PrintJobState.COMPLETED,
            started_at=started,
            provider_started_at=started,
            finished_at=started + timedelta(minutes=10),
            operator_gate_state=OperatorGateState.PENDING,
        )
        ahead.runs.insert(0, seen)

        _sync(db_session, printer, ahead)

        assert self._gates(db_session, printer)["seen"] is OperatorGateState.PENDING

    def test_a_clock_still_ahead_holds_for_the_newest_run(
        self, db_session, printer, ahead
    ) -> None:
        self._answer(db_session, printer, OperatorGateState.RELEASED)
        ahead.runs.append(_run(utcnow() + timedelta(days=31), filename="next"))

        _sync(db_session, printer, ahead)

        assert self._gates(db_session, printer) == {
            "ahead": OperatorGateState.RELEASED,
            "next": OperatorGateState.PENDING,
        }

    def test_an_upgrade_asks_nothing_about_a_run_recorded_long_ago(
        self, db_session, printer
    ) -> None:
        """A position left ahead is given up, and the known runs are read again."""
        long_ago = utcnow() - timedelta(days=20)
        run = _run(long_ago, filename="old")
        build_print_job(
            db_session,
            a_gcode_artifact(db_session, "Cube"),
            printer=printer,
            source="printer_history",
            remote_filename="old",
            state=PrintJobState.COMPLETED,
            started_at=long_ago,
            provider_started_at=long_ago,
            finished_at=long_ago + timedelta(minutes=10),
            created_at=long_ago + timedelta(hours=1),
            updated_at=long_ago + timedelta(hours=1),
        )
        build_history_sync(db_session, printer, cursor=utcnow() + timedelta(days=10))
        history = _History([run])

        assert [_sync(db_session, printer, history).read for _ in range(2)] == [0, 1]

        assert self._gates(db_session, printer) == {
            "old": OperatorGateState.NOT_REQUIRED
        }


class TestBedOfAPrintWatchedOnAWrongClock:
    """PrintStash saw both prints, so their order is known whatever their dates say."""

    @pytest.fixture
    def printer(self, db_session: Session) -> Printer:
        printer = build_printer(
            db_session,
            status=PrinterStatus.READY,
            operator_release_required=True,
            created_at=utcnow() - timedelta(days=60),
        )
        build_history_sync(db_session, printer, synced_at=utcnow() - timedelta(hours=9))
        return printer

    @staticmethod
    def _watched(
        session: Session,
        printer: Printer,
        name: str,
        *,
        hours_ago: float,
        dated: timedelta,
        **changes: Any,
    ) -> tuple[PrintJob, ProviderRun]:
        """A print of ten minutes, and the run its printer dated this far off."""
        began = utcnow() - timedelta(hours=hours_ago)
        facts: dict[str, Any] = {
            "source": "external",
            "state": PrintJobState.COMPLETED,
            "finished_at": began + timedelta(minutes=10),
            **changes,
        }
        job = build_print_job(
            session,
            a_gcode_artifact(session, name),
            printer=printer,
            remote_filename=name,
            started_at=began,
            provider_started_at=began + dated,
            **facts,
        )
        production_attempts.record(
            session, job, observed=True, end_observed=job.error is None
        )
        session.commit()
        return job, _run(began + dated, filename=name)

    @staticmethod
    def _released(hours_ago: float) -> dict[str, Any]:
        return {
            "operator_gate_state": OperatorGateState.RELEASED,
            "operator_decided_at": utcnow() - timedelta(hours=hours_ago),
        }

    @staticmethod
    def _gate(session: Session, printer: Printer, name: str) -> OperatorGateState:
        [gate] = [
            job.operator_gate_state
            for job in _attempts(session, printer)
            if job.remote_filename == name
        ]
        return gate

    @pytest.mark.parametrize("source", ["external", "vault"])
    @pytest.mark.parametrize("seen", [True, False], ids=["watched", "unseen"])
    def test_a_released_run_dated_ahead_leaves_the_hold_of_the_next_print(
        self, db_session, printer, source, seen
    ) -> None:
        _, ahead = self._watched(
            db_session,
            printer,
            "vanished",
            hours_ago=5,
            dated=timedelta(days=30),
            source=source,
            state=PrintJobState.FAILED,
            error=PROVIDER_JOB_DISAPPEARED,
            **self._released(hours_ago=4),
        )
        after = _run(utcnow() - timedelta(hours=1), filename="after")
        if seen:
            _, after = self._watched(
                db_session,
                printer,
                "after",
                hours_ago=1,
                dated=timedelta(0),
                operator_gate_state=OperatorGateState.PENDING,
            )

        _sync(db_session, printer, _History([after, ahead]))

        assert self._gate(db_session, printer, "after") is OperatorGateState.PENDING

    @pytest.mark.parametrize("before", ["released", "sent", "purged"])
    @pytest.mark.parametrize("ended", ["seen", "unseen"])
    def test_a_print_dated_before_the_last_one_keeps_the_bed(
        self, db_session, printer, before, ended
    ) -> None:
        """The printer's clock went back between the two prints."""
        earlier, earlier_run = self._watched(
            db_session,
            printer,
            "earlier",
            hours_ago=3,
            dated=timedelta(0),
            **{
                "released": self._released(hours_ago=2),
                "sent": {"source": "vault"},
                "purged": {},
            }[before],
        )
        if before == "purged":
            db_session.delete(earlier)
            db_session.commit()
        _, last_run = self._watched(
            db_session,
            printer,
            "last",
            hours_ago=1,
            dated=timedelta(hours=-4),
            **(
                {"operator_gate_state": OperatorGateState.PENDING}
                if ended == "seen"
                else {"state": PrintJobState.PRINTING, "finished_at": None}
            ),
        )

        _sync(db_session, printer, _History([last_run, earlier_run]))

        assert self._gate(db_session, printer, "last") is OperatorGateState.PENDING

    def test_a_later_watched_print_takes_the_hold_of_an_earlier_one(
        self, db_session, printer
    ) -> None:
        self._watched(
            db_session,
            printer,
            "earlier",
            hours_ago=3,
            dated=timedelta(0),
            operator_gate_state=OperatorGateState.PENDING,
        )
        _, last_run = self._watched(
            db_session,
            printer,
            "last",
            hours_ago=1,
            dated=timedelta(hours=-1),
            **self._released(hours_ago=0.5),
        )

        _sync(db_session, printer, _History([last_run]))

        assert (
            self._gate(db_session, printer, "earlier") is OperatorGateState.NOT_REQUIRED
        )

    def test_an_unseen_print_on_a_slow_clock_holds_the_bed(
        self, db_session, printer
    ) -> None:
        """The clock of the printer is always three hours behind."""
        slow = timedelta(hours=-3)
        _, watched = self._watched(
            db_session, printer, "watched", hours_ago=5, dated=slow, source="vault"
        )
        unseen = _run(utcnow() - timedelta(hours=1) + slow, filename="unseen")

        _sync(db_session, printer, _History([watched, unseen]))

        assert self._gate(db_session, printer, "unseen") is OperatorGateState.PENDING


class TestRunOutsideHistory:
    """A print the user removed neither returns nor stops the history read."""

    @pytest.mark.parametrize("removal", ["purged", "deleted"])
    def test_later_runs_are_still_recorded(
        self, db_session: Session, printer: Printer, removal: str
    ) -> None:
        removed, later = (
            replace(
                _run(utcnow() - timedelta(hours=hours), filename=name), run_id=run_id
            )
            for hours, name, run_id in (
                (5, "cube.gcode", "00000A"),
                (2, "next.gcode", "00000B"),
            )
        )
        sync = _requested(db_session, printer)
        _sync(db_session, printer, _History([removed]))
        [job] = _attempts(db_session, printer)
        if removal == "purged":
            db_session.delete(job)
        else:
            job.deleted_at = utcnow()
            db_session.add(job)
        sync = db_session.get_one(PrinterHistorySync, printer.id)
        sync.cursor = None
        db_session.add(sync)
        db_session.commit()

        report = _sync(db_session, printer, _History([removed, later]))

        assert (report.error, report.imported) == (None, 1)
        live = [row for row in _attempts(db_session, printer) if not row.deleted_at]
        assert [row.remote_filename for row in live] == ["next.gcode"]
