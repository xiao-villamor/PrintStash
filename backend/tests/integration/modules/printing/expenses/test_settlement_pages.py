"""Old prints settle in pages, so a long history costs a few Jobs and not one per print.

An upgrade or a history import makes every past print due at once. One Job each
took a full turn of the maintenance lane per print: days for a large workshop.
"""

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import datetime, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import Engine, event
from sqlmodel import Session, col, select

from app.core.time import utcnow
from app.db.models import Job, JobKind, JobState, User
from app.db.models.attempt_receipts import (
    AttemptReceipt,
    AttemptSettlement,
    ReceiptState,
)
from app.db.models.production_attempts import ProductionAttempt
from app.modules.printing.expenses import attempt_receipts, jobs, settlement_pages
from app.modules.work import service
from app.runtime.engine.inline import InlineJobEngine
from app.schemas.attempt_receipts import ManualAmounts, ReceiptInput
from tests.factories.cost_attempts import recorded_attempt
from tests.factories.energy_meters import MINUTE, START, Meter
from tests.factories.energy_meters import meter as meter
from tests.factories.identity import build_user
from tests.fakes.sqlite_work import sqlite_work

UNREADABLE_EVIDENCE = [{"per_job": True}]
AGREED = ManualAmounts(
    currency="EUR",
    material=Decimal(3),
    machine=Decimal(2),
    electricity=Decimal("0.05"),
)


@pytest.fixture
def pages_of_four(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settlement_pages, "PAGE_ATTEMPTS", 4)


@pytest.fixture
def administrator(db_session: Session) -> User:
    user = build_user(db_session, superuser=True)
    db_session.commit()
    return user


def old_prints(meter: Meter, count: int) -> list[int]:
    """Prints that ended long ago and were just made due by an upgrade."""
    rows = [
        meter.attempt((START, START + MINUTE), ordinal=ordinal + 1)
        for ordinal in range(count)
    ]
    identities = [row.id for row in rows if row.id is not None]
    jobs.request_history(meter.session, set(identities))
    meter.session.commit()
    return identities


def settle_jobs(session: Session) -> dict[str, Job]:
    session.expire_all()
    rows = session.exec(select(Job).where(Job.kind == JobKind.PRINTING_SETTLE))
    return {row.subject_key: row for row in rows}


def receipts(session: Session) -> dict[int, list[int]]:
    session.expire_all()
    versions: dict[int, list[int]] = {}
    for row in session.exec(select(AttemptReceipt).order_by(col(AttemptReceipt.id))):
        versions.setdefault(row.attempt_id, []).append(row.version)
    return versions


def pending(session: Session, *, limit: int = 10, now: datetime | None = None):
    source = jobs.SettlementSource()
    found = source.pending(session, now=now or utcnow(), limit=limit)
    return [item.subject_key for item in found]


class Context:
    """A page's Job context that lets a test act before each print."""

    job_id = "job"

    def __init__(self, page: int, before: Callable[[int], bool]) -> None:
        self.subject_key = f"history/{page}"
        self.before = before
        self.checks = 0
        self.results: list[dict[str, int]] = []

    def cancelled(self) -> bool:
        self.checks += 1
        reading_the_page = self.checks == 1
        return not reading_the_page and self.before(self.checks - 2)

    def update(self, *, result: dict[str, int]) -> None:
        self.results.append(result)


def run_step(context: Context) -> None:
    jobs._step(context)  # pyright: ignore[reportArgumentType]


@contextmanager
def receipts_per_commit(session: Session) -> Iterator[list[int]]:
    written: list[int] = []
    pending = 0

    def statement(conn, cursor, sql, parameters, context, executemany) -> None:
        nonlocal pending
        pending += sql.startswith("INSERT INTO attempt_receipts")

    def commit(conn) -> None:
        nonlocal pending
        if pending:
            written.append(pending)
        pending = 0

    engine = session.get_bind()
    assert isinstance(engine, Engine)
    event.listen(engine, "before_cursor_execute", statement)
    event.listen(engine, "commit", commit)
    try:
        yield written
    finally:
        event.remove(engine, "before_cursor_execute", statement)
        event.remove(engine, "commit", commit)


class TestSettlementSource:
    def test_settles_a_long_history_with_one_job_per_page(
        self, meter: Meter, work_engine: InlineJobEngine, pages_of_four: None
    ) -> None:
        identities = old_prints(meter, 12)

        work_engine.drain()

        assert receipts(meter.session) == {identity: [1] for identity in identities}
        settled = settle_jobs(meter.session)
        assert set(settled) == {f"history/{identity // 4}" for identity in identities}
        assert {job.state for job in settled.values()} == {JobState.COMPLETED}

    @pytest.mark.parametrize(
        ("ago", "own"),
        [
            pytest.param(timedelta(minutes=59), True, id="within-the-hour"),
            pytest.param(timedelta(minutes=61), False, id="past-the-hour"),
        ],
    )
    def test_keeps_a_job_for_a_print_that_just_finished(
        self, meter: Meter, ago: timedelta, own: bool
    ) -> None:
        finished = utcnow() - ago
        print_ = meter.attempt((finished - MINUTE, finished))
        assert print_.id is not None
        jobs.request_history(meter.session, {print_.id})
        meter.session.commit()

        page = settlement_pages.HistoryPage.containing(print_.id).subject
        assert pending(meter.session) == [f"attempt/{print_.id}" if own else page]

    def test_offers_a_just_finished_print_ahead_of_the_backlog(
        self, meter: Meter, pages_of_four: None
    ) -> None:
        old = old_prints(meter, 6)
        finished = utcnow()
        fresh = meter.attempt((finished - MINUTE, finished), ordinal=7)
        jobs.request(meter.session, fresh)
        meter.session.commit()

        due = utcnow() + timedelta(minutes=11)
        assert pending(meter.session, now=due) == [
            f"attempt/{fresh.id}",
            f"history/{old[0] // 4}",
        ]

    def test_leaves_the_lane_free_while_a_page_is_active(
        self, meter: Meter, make_job, pages_of_four: None
    ) -> None:
        old_prints(meter, 12)
        first = pending(meter.session)
        assert len(first) == 1

        make_job(kind=JobKind.PRINTING_SETTLE, subject=first[0])

        assert pending(meter.session) == []

    def test_reads_the_same_work_from_a_longer_backlog(self, meter: Meter) -> None:
        old_prints(meter, 20)
        with sqlite_work(meter.session) as short:
            pending(meter.session, limit=2)
        old_prints(meter, 600)
        with sqlite_work(meter.session) as long:
            pending(meter.session, limit=2)

        assert long.instructions <= short.instructions + 500


class TestSettlePage:
    def test_commits_each_print_on_its_own(
        self, meter: Meter, work_engine: InlineJobEngine
    ) -> None:
        old_prints(meter, 5)

        with receipts_per_commit(meter.session) as written:
            work_engine.drain()

        assert written == [1] * 5

    def test_resumes_after_a_stop_without_repeating_a_print(
        self, meter: Meter, work_engine: InlineJobEngine
    ) -> None:
        identities = old_prints(meter, 5)

        def die(done: int) -> bool:
            if done == 2:
                raise SystemExit
            return False

        page = settlement_pages.HistoryPage.containing(identities[0]).number
        with pytest.raises(SystemExit):
            run_step(Context(page, die))
        assert receipts(meter.session) == {i: [1] for i in identities[:2]}

        work_engine.drain()

        assert receipts(meter.session) == {i: [1] for i in identities}

    def test_continues_in_another_job_when_its_time_is_up(
        self,
        meter: Meter,
        work_engine: InlineJobEngine,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setattr(settlement_pages, "SLICE_SECONDS", 0.0)
        identities = old_prints(meter, 2)

        work_engine.drain()

        assert receipts(meter.session) == {i: [1] for i in identities}
        count = select(Job).where(Job.kind == JobKind.PRINTING_SETTLE)
        assert len(meter.session.exec(count).all()) == 2

    def test_keeps_a_receipt_closed_while_the_page_runs(
        self, meter: Meter, administrator: User
    ) -> None:
        rows = [recorded_attempt(meter.session) for _ in range(2)]
        for row in rows:
            row.finished_at = START
        first, second = (row.id for row in rows if row.id is not None)
        jobs.request_history(meter.session, {first, second})
        meter.session.commit()

        def close_the_second(done: int) -> bool:
            if done == 1:
                attempt = meter.session.get(ProductionAttempt, second)
                assert attempt is not None
                shown = attempt_receipts.preview(meter.session, attempt)
                attempt_receipts.write(
                    meter.session,
                    administrator,
                    second,
                    ReceiptInput(
                        manual=AGREED,
                        reason="Agreed with the customer",
                        close=True,
                        version=shown.version,
                        preview_hash=shown.preview_hash,
                    ),
                    "close-second",
                )
            return False

        page = settlement_pages.HistoryPage.containing(first).number
        run_step(Context(page, close_the_second))

        assert receipts(meter.session) == {first: [1], second: [1]}
        kept = attempt_receipts.latest(meter.session, second)
        assert kept is not None
        assert (kept.state, kept.manual) == (ReceiptState.CLOSED, AGREED)

    def test_records_a_failure_on_the_print_that_failed(
        self, meter: Meter, work_engine: InlineJobEngine
    ) -> None:
        good, bad, last = old_prints(meter, 3)
        row = meter.session.get(ProductionAttempt, bad)
        assert row is not None
        row.energy_fields = UNREADABLE_EVIDENCE
        meter.session.commit()

        work_engine.drain()

        assert receipts(meter.session) == {good: [1], last: [1]}
        settled = settle_jobs(meter.session)
        page = settlement_pages.HistoryPage.containing(good).subject
        assert {key: job.state for key, job in settled.items()} == {
            page: JobState.COMPLETED,
            f"attempt/{bad}": JobState.FAILED,
        }
        work = meter.session.get(AttemptSettlement, bad)
        assert work is not None
        assert (work.due_at, work.error_code) == (None, "reconciliation_failed")


class TestPageHooks:
    def test_cancel_withdraws_only_its_own_prints(
        self,
        meter: Meter,
        work_engine: InlineJobEngine,
        administrator: User,
        make_job,
        pages_of_four: None,
    ) -> None:
        identities = old_prints(meter, 8)
        page = identities[0] // 4
        job = make_job(kind=JobKind.PRINTING_SETTLE, subject=f"history/{page}")

        service.cancel(job.id, actor=administrator)
        work_engine.drain()

        others = [i for i in identities if i // 4 != page]
        assert receipts(meter.session) == {i: [1] for i in others}

    def test_retry_settles_a_cancelled_page(
        self,
        meter: Meter,
        work_engine: InlineJobEngine,
        administrator: User,
        make_job,
    ) -> None:
        identities = old_prints(meter, 3)
        page = settlement_pages.HistoryPage.containing(identities[0]).subject
        job = make_job(kind=JobKind.PRINTING_SETTLE, subject=page)
        service.cancel(job.id, actor=administrator)
        work_engine.drain()
        assert receipts(meter.session) == {}

        service.retry(job.id, actor=administrator)
        work_engine.drain()

        assert receipts(meter.session) == {i: [1] for i in identities}

    def test_retry_leaves_settled_prints_alone(
        self, meter: Meter, work_engine: InlineJobEngine
    ) -> None:
        identities = old_prints(meter, 2)
        work_engine.drain()
        page = settlement_pages.HistoryPage.containing(identities[0]).subject

        assert jobs._retry(meter.session, page) is False
        assert pending(meter.session) == []

    def test_cancel_stops_a_running_page(self, meter: Meter) -> None:
        identities = old_prints(meter, 4)
        page = settlement_pages.HistoryPage.containing(identities[0])
        context = Context(page.number, lambda done: done == 2)

        run_step(context)

        assert receipts(meter.session) == {i: [1] for i in identities[:2]}
        assert context.results == [{"settled": 2, "set_apart": 0}]

    def test_a_failed_page_gives_each_print_its_own_job(
        self, meter: Meter, work_engine: InlineJobEngine
    ) -> None:
        identities = old_prints(meter, 3)
        page = settlement_pages.HistoryPage.containing(identities[0]).subject

        jobs._failed(meter.session, page, "interrupted_repeatedly")
        meter.session.commit()

        assert pending(meter.session) == [f"attempt/{i}" for i in identities]
        work_engine.drain()
        assert receipts(meter.session) == {i: [1] for i in identities}
