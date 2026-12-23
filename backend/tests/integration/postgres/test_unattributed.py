"""The placeholder of unknown prints, when two starts meet on it.

A refused start removes the placeholder it created. Another start can be about
to use it at that moment, and the two databases hold it off differently: SQLite
with its one writer, PostgreSQL with a lock on the row.
"""

from collections.abc import Callable, Iterator
from concurrent.futures import Future, ThreadPoolExecutor
from concurrent.futures import TimeoutError as StillWaiting
from threading import Event

import pytest
from sqlalchemy import Engine, event
from sqlmodel import Session, SQLModel, create_engine, select

from app.db.migrate import run_migrations
from app.db.models import File, Model, Printer, PrintJob
from app.db.session import _set_sqlite_pragmas
from app.db.url import normalize_database_url
from app.modules.printing.unattributed import (
    ensure_unattributed_artifact,
    forget_unused_unattributed_artifact,
)
from tests.containers import fresh_postgres_database
from tests.factories import build_print_job, build_printer

_NOT_YET_S = 0.5
_SOON_S = 10


@pytest.fixture(params=["sqlite", "postgresql"])
def engine(request, tmp_path) -> Iterator[Engine]:
    if request.param == "sqlite":
        engine = create_engine(
            f"sqlite:///{tmp_path / 'vault.sqlite'}",
            connect_args={"check_same_thread": False},
        )
        event.listen(engine, "connect", _set_sqlite_pragmas)
        SQLModel.metadata.create_all(engine)
    else:
        url = fresh_postgres_database("unattributed")
        run_migrations(url)
        engine = create_engine(
            normalize_database_url(url),
            connect_args={"options": "-c lock_timeout=10000"},
        )
    with Session(engine) as setup:
        build_printer(setup)
    try:
        yield engine
    finally:
        engine.dispose()


@pytest.fixture
def meanwhile(engine) -> Iterator[Callable]:
    """Run an operation in a session and thread of its own."""

    def run(operation):
        with Session(engine) as session:
            return operation(session)

    with ThreadPoolExecutor(1) as pool:
        yield lambda operation: pool.submit(run, operation)


def _assert_waiting(future: Future) -> None:
    with pytest.raises(StillWaiting):
        future.result(timeout=_NOT_YET_S)


def _record_a_print(session: Session) -> int:
    """Record a job the way a start does: both rows in one transaction."""
    printer = session.exec(select(Printer)).one()
    file_id, _ = ensure_unattributed_artifact(session)
    placeholder = session.get_one(File, file_id)
    job = build_print_job(session, placeholder, printer=printer, source="external")
    assert job.id is not None
    return job.id


class TestPlaceholderOfUnknownPrints:
    def test_removal_waits_for_a_start_about_to_use_it(self, engine, meanwhile):
        with Session(engine) as refused:
            placeholder = ensure_unattributed_artifact(refused)
            refused.commit()

        with Session(engine) as starting:
            assert ensure_unattributed_artifact(starting) == placeholder
            removal = meanwhile(forget_unused_unattributed_artifact)
            _assert_waiting(removal)
            job_id = _record_a_print(starting)
        removal.result(timeout=_SOON_S)

        with Session(engine) as check:
            job = check.get_one(PrintJob, job_id)
            assert (job.file_id, job.model_id) == placeholder
            assert check.get(File, job.file_id) is not None

    def test_a_start_waits_for_the_removal(self, engine, meanwhile):
        removing, resume = Event(), Event()

        @event.listens_for(engine, "after_cursor_execute")
        def hold(_connection, _cursor, statement, *_args):
            if statement.startswith("DELETE FROM files"):
                removing.set()
                assert resume.wait(_SOON_S)

        with Session(engine) as refused, ThreadPoolExecutor(1) as other:
            ensure_unattributed_artifact(refused)
            refused.commit()
            removal = other.submit(forget_unused_unattributed_artifact, refused)
            assert removing.wait(_SOON_S)
            start = meanwhile(_record_a_print)
            _assert_waiting(start)
            resume.set()
            removal.result(timeout=_SOON_S)
            job_id = start.result(timeout=_SOON_S)

        with Session(engine) as check:
            job = check.get_one(PrintJob, job_id)
            assert check.exec(select(File.id)).all() == [job.file_id]
            assert check.exec(select(Model.id)).all() == [job.model_id]

    def test_two_first_starts_share_it(self, engine, meanwhile):
        with Session(engine) as first:
            placeholder = ensure_unattributed_artifact(first)
            second = meanwhile(ensure_unattributed_artifact)
            _assert_waiting(second)
            first.commit()

        assert second.result(timeout=_SOON_S) == placeholder

    def test_removal_without_users_leaves_nothing(self, engine):
        with Session(engine) as session:
            ensure_unattributed_artifact(session)
            session.commit()

            forget_unused_unattributed_artifact(session)

            assert session.exec(select(File)).all() == []
            assert session.exec(select(Model)).all() == []
