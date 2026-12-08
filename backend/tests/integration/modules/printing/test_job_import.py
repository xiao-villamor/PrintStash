"""Moonraker history import records each print run exactly once.

A printer can run the same G-code many times. Each run must become its own
attempt on the Model, and so its own print in Statistics. A run PrintStash
already recorded (by dispatch, live tracking, or an earlier import) must not
be recorded a second time. Every behaviour runs on SQLite and on a migrated
PostgreSQL, where the import's row lock and timestamp round trips differ.
"""

from __future__ import annotations

import asyncio
from collections.abc import Iterator
from datetime import UTC, datetime
from unittest.mock import AsyncMock, patch

import pytest
from sqlalchemy import Engine
from sqlmodel import Session, col, create_engine, select

from app.db.migrate import run_migrations
from app.db.models import (
    File,
    FileRevisionStatus,
    FileType,
    Printer,
    PrintJob,
    PrintJobState,
)
from app.db.session import (
    SQLiteSessionFactory,
    get_session_factory,
    override_session_factory,
)
from app.db.url import normalize_database_url
from app.modules.analytics.monthly_prints import monthly_printer_totals
from app.modules.printing import job_import
from app.modules.printing.moonraker import MoonrakerError
from app.modules.printing.unattributed import ensure_unattributed_artifact
from tests.containers import fresh_postgres_database

FIRST_START = 1_700_000_000.25
FIRST_END = FIRST_START + 600
SECOND_START = FIRST_END + 30
SECOND_END = SECOND_START + 900


def _instant(epoch: float) -> datetime:
    return datetime.fromtimestamp(epoch, tz=UTC).replace(tzinfo=None)


def _run(
    start: float = FIRST_START,
    end: float | None = FIRST_END,
    *,
    filename: str = "Benchy.gcode",
    status: str = "completed",
    job_id: str = "000001",
) -> dict:
    return {
        "job_id": job_id,
        "filename": filename,
        "status": status,
        "start_time": start,
        "end_time": end,
        "print_duration": None if end is None else end - start,
    }


def _import(session: Session, file: File, printer: Printer, history: list[dict]):
    with patch(
        "app.modules.printing.job_import.MoonrakerClient.get_print_history",
        new=AsyncMock(return_value=history),
    ):
        report = asyncio.run(
            job_import.import_print_jobs_from_printer(
                model_id=file.model_id,
                printer_id=printer.id,
                moonraker_url="http://10.0.0.1:7125",
                moonraker_api_key=None,
            )
        )
    session.expire_all()
    return report


def _attempts(session: Session, file: File) -> list[PrintJob]:
    return list(
        session.exec(
            select(PrintJob)
            .where(PrintJob.model_id == file.model_id)
            .order_by(col(PrintJob.started_at))
        ).all()
    )


@pytest.fixture(scope="module")
def postgres_vault() -> Iterator[Engine]:
    url = fresh_postgres_database("job_import")
    run_migrations(url)
    engine = create_engine(normalize_database_url(url))
    try:
        yield engine
    finally:
        engine.dispose()


@pytest.fixture(
    params=[
        pytest.param("sqlite", id="sqlite"),
        pytest.param("postgresql", id="postgres", marks=pytest.mark.postgres),
    ]
)
def db_session(
    request: pytest.FixtureRequest, db_session: Session
) -> Iterator[Session]:
    """The suite's SQLite session, or one on a migrated PostgreSQL vault."""
    if request.param == "sqlite":
        yield db_session
        return
    engine = request.getfixturevalue("postgres_vault")
    with engine.begin() as connection:
        tables = connection.exec_driver_sql(
            "SELECT tablename FROM pg_tables WHERE schemaname = 'public' "
            "AND tablename <> 'alembic_version'"
        ).scalars()
        quoted = ", ".join(f'"{table}"' for table in tables)
        connection.exec_driver_sql(f"TRUNCATE TABLE {quoted} RESTART IDENTITY CASCADE")
    previous = get_session_factory()
    override_session_factory(SQLiteSessionFactory(engine))
    try:
        with Session(engine) as session:
            yield session
    finally:
        override_session_factory(previous)


@pytest.fixture
def gcode(make_model, make_file) -> File:
    return make_file(make_model(), filename="Benchy.gcode", file_type=FileType.GCODE)


@pytest.fixture
def printer(make_printer) -> Printer:
    return make_printer(name="Voron", moonraker_url="http://10.0.0.1:7125")


class TestRunIdentity:
    def test_preserves_reports_across_reused_job_id(self, db_session, gcode, printer):
        first = _run()
        second = _run(SECOND_START, SECOND_END)
        first["auxiliary_data"] = [
            {"provider": "filaman", "name": "spool_ids", "value": [56, None, 56, 19]}
        ]
        second["auxiliary_data"] = [
            {"provider": "spoolman", "name": "spool_ids", "value": [22]}
        ]

        _import(db_session, gcode, printer, [second, first])
        _import(db_session, gcode, printer, [second, first])

        assert [
            [row["spool_id"] for row in job.reported_spools or []]
            for job in _attempts(db_session, gcode)
        ] == [[56, 19], [22]]

    def test_keeps_report_without_catalog(self, db_session, gcode, printer):
        source = _run()
        source["auxiliary_data"] = [
            {"provider": "filaman", "name": "spool_ids", "value": [12]}
        ]
        _import(db_session, gcode, printer, [_run()])
        _import(db_session, gcode, printer, [source])
        [job] = _attempts(db_session, gcode)
        [spool] = job.reported_spools or []

        assert (spool["spool_id"], spool["provider"], spool["tool_key"]) == (
            12,
            "filaman",
            None,
        )

    def test_imports_each_run_of_one_file(self, db_session, gcode, printer):
        history = [
            _run(SECOND_START, SECOND_END, job_id="000002"),
            _run(status="cancelled"),
        ]

        report = _import(db_session, gcode, printer, history)

        assert [entry.imported for entry in report] == [True, True]
        assert [
            (job.file_id, job.state, job.started_at)
            for job in _attempts(db_session, gcode)
        ] == [
            (gcode.id, PrintJobState.CANCELLED, _instant(FIRST_START)),
            (gcode.id, PrintJobState.COMPLETED, _instant(SECOND_START)),
        ]

    def test_reimport_leaves_imported_runs(self, db_session, gcode, printer):
        history = [_run(SECOND_START, SECOND_END, job_id="000002"), _run()]
        _import(db_session, gcode, printer, history)

        report = _import(db_session, gcode, printer, history)

        assert [entry.imported for entry in report] == [False, False]
        assert len(_attempts(db_session, gcode)) == 2

    def test_reports_a_repeated_entry_once(self, db_session, gcode, printer):
        report = _import(db_session, gcode, printer, [_run(), _run()])

        assert [entry.imported for entry in report] == [True, False]
        assert len(_attempts(db_session, gcode)) == 1

    def test_imports_a_reused_job_id_as_a_new_run(self, db_session, gcode, printer):
        _import(db_session, gcode, printer, [_run()])

        report = _import(db_session, gcode, printer, [_run(SECOND_START, SECOND_END)])

        assert [entry.imported for entry in report] == [True]
        assert len(_attempts(db_session, gcode)) == 2

    def test_matches_filenames_case_insensitively(
        self, db_session, gcode, printer, make_print_job
    ):
        make_print_job(
            gcode,
            printer=printer,
            state=PrintJobState.COMPLETED,
            source="printer_history",
            started_at=_instant(FIRST_START),
            finished_at=_instant(FIRST_END),
        )

        report = _import(db_session, gcode, printer, [_run(filename="benchy.GCODE")])

        assert [entry.imported for entry in report] == [False]
        assert len(_attempts(db_session, gcode)) == 1

    def test_matches_non_ascii_filenames_case_insensitively(
        self, db_session, printer, make_model, make_file, make_print_job
    ):
        revision = make_file(
            make_model(), filename="RÉVISION.gcode", file_type=FileType.GCODE
        )
        make_print_job(
            revision,
            printer=printer,
            state=PrintJobState.COMPLETED,
            source="vault",
            started_at=_instant(FIRST_START - 5),
            finished_at=_instant(FIRST_END + 5),
        )

        report = _import(
            db_session, revision, printer, [_run(filename="révision.gcode")]
        )

        assert [entry.imported for entry in report] == [False]

    def test_skips_files_outside_the_model(self, db_session, gcode, printer):
        report = _import(db_session, gcode, printer, [_run(filename="unrelated.gcode")])

        assert report == []
        assert _attempts(db_session, gcode) == []

    def test_rejects_an_entry_without_a_start_time(self, db_session, gcode, printer):
        entry = _run()
        del entry["start_time"]

        with pytest.raises(MoonrakerError, match="start_time"):
            _import(db_session, gcode, printer, [entry])

        assert _attempts(db_session, gcode) == []


class TestOutcomes:
    @pytest.mark.parametrize(
        ("status", "state"),
        [
            ("completed", PrintJobState.COMPLETED),
            ("cancelled", PrintJobState.CANCELLED),
            ("error", PrintJobState.FAILED),
            ("klippy_shutdown", PrintJobState.FAILED),
            ("klippy_disconnect", PrintJobState.FAILED),
            ("server_exit", PrintJobState.FAILED),
            ("interrupted", PrintJobState.FAILED),
        ],
    )
    def test_records_the_reported_outcome(
        self, db_session, gcode, printer, status, state
    ):
        _import(db_session, gcode, printer, [_run(status=status)])

        assert [job.state for job in _attempts(db_session, gcode)] == [state]

    def test_waits_for_a_terminal_result(self, db_session, gcode, printer):
        active = _import(
            db_session, gcode, printer, [_run(end=None, status="in_progress")]
        )
        finished = _import(db_session, gcode, printer, [_run(status="cancelled")])

        assert active == []
        assert [entry.imported for entry in finished] == [True]
        assert [job.state for job in _attempts(db_session, gcode)] == [
            PrintJobState.CANCELLED
        ]


class TestRecordedRuns:
    def test_recognizes_a_dispatched_print(
        self, db_session, gcode, printer, make_print_job
    ):
        # PrintStash's clock starts at dispatch, before the upload finishes.
        make_print_job(
            gcode,
            printer=printer,
            state=PrintJobState.COMPLETED,
            source="vault",
            started_at=_instant(FIRST_START - 240),
            finished_at=_instant(FIRST_END + 5),
        )

        report = _import(db_session, gcode, printer, [_run()])

        assert [entry.imported for entry in report] == [False]
        assert len(_attempts(db_session, gcode)) == 1

    def test_recognizes_a_print_still_tracked_as_active(
        self, db_session, gcode, printer, make_print_job
    ):
        make_print_job(
            gcode,
            printer=printer,
            state=PrintJobState.PRINTING,
            source="vault",
            started_at=_instant(FIRST_START - 240),
        )

        report = _import(db_session, gcode, printer, [_run()])

        assert [entry.imported for entry in report] == [False]

    def test_imports_a_reprint_of_a_dispatched_print(
        self, db_session, gcode, printer, make_print_job
    ):
        dispatched = make_print_job(
            gcode,
            printer=printer,
            state=PrintJobState.COMPLETED,
            source="vault",
            started_at=_instant(FIRST_START - 5),
            finished_at=_instant(FIRST_END + 5),
        )

        report = _import(
            db_session,
            gcode,
            printer,
            [_run(SECOND_START, SECOND_END, status="cancelled"), _run()],
        )

        assert [entry.imported for entry in report] == [True, False]
        attempts = _attempts(db_session, gcode)
        assert [job.state for job in attempts] == [
            PrintJobState.COMPLETED,
            PrintJobState.CANCELLED,
        ]
        assert attempts[0].id == dispatched.id

    def test_imports_a_quick_reprint_after_a_recorded_run(
        self, db_session, gcode, printer, make_print_job
    ):
        make_print_job(
            gcode,
            printer=printer,
            state=PrintJobState.COMPLETED,
            source="vault",
            started_at=_instant(FIRST_START - 5),
            finished_at=_instant(FIRST_END + 5),
        )

        report = _import(
            db_session,
            gcode,
            printer,
            [_run(SECOND_START, SECOND_START + 10, status="cancelled")],
        )

        assert [entry.imported for entry in report] == [True]
        assert len(_attempts(db_session, gcode)) == 2

    def test_pairs_a_recorded_print_with_its_nearest_run(
        self, db_session, gcode, printer, make_print_job
    ):
        # The second run starts 30 s after the first ends, inside the clock
        # tolerance of the first. The recorded print still belongs to it.
        make_print_job(
            gcode,
            printer=printer,
            state=PrintJobState.COMPLETED,
            source="vault",
            started_at=_instant(SECOND_START - 10),
            finished_at=_instant(SECOND_END + 5),
        )

        report = _import(
            db_session,
            gcode,
            printer,
            [_run(SECOND_START, SECOND_END), _run(status="cancelled")],
        )

        assert [(entry.start_time, entry.imported) for entry in report] == [
            (SECOND_START, False),
            (FIRST_START, True),
        ]

    def test_counts_an_untimed_attempt_as_one_run(
        self, db_session, gcode, printer, make_print_job
    ):
        make_print_job(
            gcode, printer=printer, state=PrintJobState.COMPLETED, source="manual"
        )

        report = _import(
            db_session, gcode, printer, [_run(SECOND_START, SECOND_END), _run()]
        )

        assert sorted(entry.imported for entry in report) == [False, True]
        assert len(_attempts(db_session, gcode)) == 2

    def test_leaves_a_run_recorded_on_another_model(
        self, db_session, gcode, printer, make_model, make_file, make_print_job
    ):
        other = make_file(
            make_model(), filename="Benchy.gcode", file_type=FileType.GCODE
        )
        recorded = make_print_job(
            other,
            printer=printer,
            state=PrintJobState.COMPLETED,
            started_at=_instant(FIRST_START),
            finished_at=_instant(FIRST_END),
        )

        report = _import(db_session, gcode, printer, [_run()])

        assert [entry.imported for entry in report] == [False]
        assert _attempts(db_session, gcode) == []
        assert db_session.get_one(PrintJob, recorded.id).model_id == other.model_id


class TestUnattributedCapture:
    @pytest.fixture
    def captured(self, db_session, printer, make_print_job) -> PrintJob:
        external_id, _ = ensure_unattributed_artifact(db_session)
        return make_print_job(
            db_session.get_one(File, external_id),
            printer=printer,
            remote_filename="Benchy.gcode",
            state=PrintJobState.COMPLETED,
            source="external",
            started_at=_instant(FIRST_START + 2),
            finished_at=_instant(FIRST_END + 3),
        )

    def test_attaches_the_capture_to_the_revision(
        self, db_session, gcode, printer, captured
    ):
        report = _import(db_session, gcode, printer, [_run()])

        assert [entry.imported for entry in report] == [True]
        assert [(job.id, job.file_id) for job in _attempts(db_session, gcode)] == [
            (captured.id, gcode.id)
        ]

    def test_attached_completion_promotes_the_revision(
        self, db_session, gcode, printer, captured
    ):
        _import(db_session, gcode, printer, [_run()])

        assert (
            db_session.get_one(File, gcode.id).revision_status
            == FileRevisionStatus.KNOWN_GOOD
        )


class TestStatistics:
    def test_counts_each_imported_reprint(self, db_session, gcode, printer):
        _import(
            db_session,
            gcode,
            printer,
            [
                _run(SECOND_START, SECOND_END, job_id="000002"),
                _run(status="cancelled"),
                _run(SECOND_END + 60, SECOND_END + 600, job_id="000003"),
            ],
        )

        [month] = monthly_printer_totals(db_session)
        assert (month.printer_id, month.completed, month.cancelled) == (
            printer.id,
            2,
            1,
        )

    def test_counts_an_attached_capture_once(
        self, db_session, gcode, printer, make_print_job
    ):
        external_id, _ = ensure_unattributed_artifact(db_session)
        make_print_job(
            db_session.get_one(File, external_id),
            printer=printer,
            remote_filename="Benchy.gcode",
            state=PrintJobState.COMPLETED,
            source="external",
            started_at=_instant(FIRST_START),
            finished_at=_instant(FIRST_END),
        )

        _import(db_session, gcode, printer, [_run()])

        [month] = monthly_printer_totals(db_session)
        assert month.completed == 1
