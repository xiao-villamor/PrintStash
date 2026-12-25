"""Settling a history page against PostgreSQL row locks and concurrent workers.

SQLite's single writer already orders two runs of one page. On PostgreSQL a
resubmitted page can overlap the execution it replaces.
"""

from collections import Counter
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from threading import Barrier

import pytest
from sqlmodel import Session, create_engine, select

from app.core.time import utcnow
from app.db.migrate import run_migrations
from app.db.models.attempt_receipts import AttemptReceipt
from app.db.session import (
    SQLiteSessionFactory,
    get_session_factory,
    override_session_factory,
)
from app.db.url import normalize_database_url
from app.modules.printing.expenses import jobs
from tests.containers import fresh_postgres_database
from tests.factories.energy_meters import MINUTE, START, Meter
from tests.factories.printers import build_printer

pytestmark = pytest.mark.postgres
PRINTS = 12


@pytest.fixture
def session() -> Iterator[Session]:
    url = fresh_postgres_database("settlement_pages")
    run_migrations(url)
    engine = create_engine(normalize_database_url(url), pool_size=8)
    previous = get_session_factory()
    override_session_factory(SQLiteSessionFactory(engine))
    try:
        with Session(engine) as session:
            yield session
    finally:
        override_session_factory(previous)
        engine.dispose()


@pytest.fixture
def page(session: Session) -> str:
    """The subject of a page of old prints made due together."""
    printer = build_printer(session)
    assert printer.id is not None
    meter = Meter(session, printer.id)
    rows = [
        meter.attempt((START, START + MINUTE), ordinal=ordinal + 1)
        for ordinal in range(PRINTS)
    ]
    jobs.request_history(session, {row.id for row in rows if row.id is not None})
    session.commit()
    found = jobs.SettlementSource().pending(session, now=utcnow(), limit=10)
    session.commit()
    assert len(found) == 1
    return found[0].subject_key


class Context:
    job_id = "job"

    def __init__(self, subject: str) -> None:
        self.subject_key = subject

    def cancelled(self) -> bool:
        return False

    def update(self, **_fields: object) -> None:
        return None


def receipts(session: Session) -> Counter[int]:
    return Counter(session.exec(select(AttemptReceipt.attempt_id)))


class TestSettlePage:
    def test_overlapping_runs_settle_each_print_once(
        self, session: Session, page: str
    ) -> None:
        together = Barrier(2)

        def run() -> None:
            together.wait()
            jobs._step(Context(page))  # pyright: ignore[reportArgumentType]

        with ThreadPoolExecutor(max_workers=2) as pool:
            for run_ in [pool.submit(copy_context().run, run) for _ in range(2)]:
                run_.result()

        settled = receipts(session)
        assert len(settled) == PRINTS
        assert set(settled.values()) == {1}

    def test_retry_settles_a_withdrawn_page(self, session: Session, page: str) -> None:
        jobs.cancel(session, page)
        session.commit()
        assert jobs.SettlementSource().pending(session, now=utcnow(), limit=10) == []

        assert jobs._retry(session, page) is True
        session.commit()
        jobs._step(Context(page))  # pyright: ignore[reportArgumentType]

        assert len(receipts(session)) == PRINTS
