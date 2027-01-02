"""Printer history import records each print run exactly once.

A printer can run the same G-code many times. Each run must become its own
attempt on the Model, and so its own print in Statistics. A run PrintStash
already recorded (by dispatch, live tracking, or an earlier import) must not
be recorded a second time. Every behaviour runs on SQLite and on a migrated
PostgreSQL, where the import's row lock and timestamp round trips differ.
"""

from __future__ import annotations

import asyncio
from collections.abc import Iterator
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from functools import partial
from unittest.mock import AsyncMock, patch

import httpx
import pytest
from printstash_core.printers import ProviderRun, RunOutcome, RunSpools
from printstash_core.printers.history import SliceFacts
from sqlalchemy import Engine, func
from sqlmodel import Session, col, create_engine, select

from app.db.migrate import run_migrations
from app.db.models import (
    FailureCategory,
    File,
    FileRevisionStatus,
    FileType,
    Model,
    OperatorGateState,
    Printer,
    PrinterProvider,
    PrintFailure,
    PrintJob,
    PrintJobSpool,
    PrintJobState,
    PrintSpoolRole,
    SpoolConsumptionReceipt,
)
from app.db.models.production_attempts import ProductionAttempt
from app.db.models.spool_consumption import (
    SpoolConsumptionReason,
    SpoolConsumptionState,
)
from app.db.models.types import PROVIDER_JOB_DISAPPEARED
from app.db.session import (
    SQLiteSessionFactory,
    get_session_factory,
    override_session_factory,
)
from app.db.url import normalize_database_url
from app.modules.administration import runtime_config
from app.modules.analytics.monthly_prints import monthly_printer_totals
from app.modules.printing import (
    failure_categories,
    job_import,
    print_spools,
    production_attempts,
)
from app.modules.printing.moonraker import MoonrakerClient, MoonrakerError
from app.modules.printing.printer_files import build_traceable_remote_filename
from app.modules.printing.unattributed import ensure_unattributed_artifact
from app.schemas.production_costing import JobCostRates
from tests.containers import fresh_postgres_database
from tests.factories import (
    build_filament_profile,
    build_history_sync,
    build_metadata,
)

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
    spools: dict[str, list[int]] | None = None,
) -> dict:
    entry = {
        "job_id": job_id,
        "filename": filename,
        "status": status,
        "start_time": start,
        "end_time": end,
        "print_duration": None if end is None else end - start,
    }
    if spools is not None:
        # Moonraker's history auxiliary field for the spools a run used.
        entry["auxiliary_data"] = [
            {
                "provider": provider,
                "name": "spool_ids",
                "value": ids,
                "description": "Spool IDs used",
                "units": None,
            }
            for provider, ids in spools.items()
        ]
    return entry


class _MoonrakerHistory:
    """Moonraker's history endpoints, answering with fixed jobs."""

    def __init__(self, jobs: list[dict]) -> None:
        self.jobs = jobs

    async def request(self, _method: str, url: str, **_kwargs: object):
        if url.endswith("/server/history/totals"):
            totals = {"job_totals": {"total_jobs": len(self.jobs)}}
            return httpx.Response(200, json={"result": totals})
        return httpx.Response(200, json={"result": {"jobs": self.jobs}})


def _import(session: Session, file: File, printer: Printer, history: list[dict]):
    client = MoonrakerClient("http://10.0.0.1:7125")
    with patch(
        "app.modules.printing.moonraker.get_http_client",
        return_value=_MoonrakerHistory(history),
    ):
        report = asyncio.run(
            job_import.import_print_jobs_from_printer(
                model_id=file.model_id,
                printer_id=printer.id,
                client=client,
                capabilities=client.capabilities,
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


@pytest.fixture
def make_history_sync(db_session):
    return partial(build_history_sync, db_session)


class TestRunIdentity:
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

    @pytest.mark.parametrize(
        ("status", "error", "categories"),
        [
            ("server_exit", "print_end_unexplained", 0),
            ("interrupted", None, 1),
            ("error", None, 1),
        ],
    )
    def test_tells_an_end_nobody_saw_from_a_failure(
        self, db_session, gcode, printer, status, error, categories
    ):
        _import(db_session, gcode, printer, [_run(status=status)])

        assert [job.error for job in _attempts(db_session, gcode)] == [error]
        assert len(db_session.exec(select(PrintFailure)).all()) == categories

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

        # The report lists runs oldest first, as the printer's history does.
        assert [entry.imported for entry in report] == [False, True]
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
            (FIRST_START, True),
            (SECOND_START, False),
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

    def test_attached_completion_leaves_the_revision_unmarked(
        self, db_session, gcode, printer, captured
    ):
        _import(db_session, gcode, printer, [_run()])

        assert db_session.get_one(File, gcode.id).revision_status is None


class TestRevisionNames:
    """A printer's filename is rarely the exact name the Library stores."""

    @pytest.fixture
    def archive(self, make_model, make_file) -> File:
        return make_file(
            make_model(), filename="Benchy.gcode.3mf", file_type=FileType.GCODE
        )

    @pytest.fixture(params=["model", "library"])
    def attributed(self, request, db_session, printer):
        """The revision one run is attributed to, through either kind of import."""

        def run(
            revision: File,
            filename: str,
            size: int | None = None,
            sliced: SliceFacts = SliceFacts(),
        ) -> int | None:
            report = job_import.import_runs(
                db_session,
                printer_id=printer.id,
                runs=[_provider_run(filename=filename, file_size=size, sliced=sliced)],
                model_id=revision.model_id if request.param == "model" else None,
            )
            db_session.expire_all()
            return report[0].file_id if report else None

        return run

    @pytest.mark.parametrize(
        ("stored", "reported"),
        [
            pytest.param("Benchy.gcode.3mf", "Benchy.gcode", id="extracted"),
            pytest.param("Benchy.gcode.3mf", "benchy.GCODE", id="extracted-any-case"),
            pytest.param("Benchy.gcode.3mf", "boats/Benchy.gcode", id="folder-extract"),
            pytest.param("Benchy.gcode", "boats/Benchy.gcode", id="folder"),
            pytest.param("RÉVISION.gcode", "RÉVISION.gcode", id="non-ascii"),
            pytest.param(
                "RÉVISION.gcode.3mf", "RÉVISION.gcode", id="non-ascii-extract"
            ),
        ],
    )
    def test_attributes_a_run_of_the_same_revision(
        self, make_model, make_file, attributed, stored, reported
    ):
        revision = make_file(make_model(), filename=stored, file_type=FileType.GCODE)

        assert attributed(revision, reported) == revision.id

    @pytest.fixture
    def sized(self, make_model, make_file):
        def make(size: int, model: Model | None = None) -> File:
            return make_file(
                model or make_model(),
                filename="Benchy.gcode",
                file_type=FileType.GCODE,
                size_bytes=size,
            )

        return make

    def test_takes_the_revision_with_the_size_of_the_file(
        self, sized, attributed, db_session
    ):
        printed = sized(900)
        sized(1200, db_session.get_one(Model, printed.model_id))

        assert attributed(printed, "Benchy.gcode", 900) == printed.id

    @pytest.mark.parametrize(
        ("sliced", "expected"),
        [
            pytest.param(SliceFacts(1440, 2110.5), "older", id="older-slice"),
            pytest.param(SliceFacts(1440, 700.0), "older", id="only-the-time"),
            pytest.param(SliceFacts(1812, 2530.1), "newest", id="newest-slice"),
            pytest.param(SliceFacts(60, 9.0), None, id="another-slice"),
            pytest.param(SliceFacts(), "newest", id="unread"),
        ],
    )
    def test_the_slice_tells_revisions_of_another_size_apart(
        self, sized, attributed, db_session, sliced, expected
    ):
        older = sized(900)
        newest = sized(950, db_session.get_one(Model, older.model_id))
        for file, seconds, length in ((older, 1440, 2110.54), (newest, 1812, 2530.1)):
            build_metadata(
                db_session, file, estimated_time_s=seconds, filament_length_mm=length
            )
        known = {older.id: "older", newest.id: "newest"}

        found = attributed(older, "Benchy.gcode", 1200, sliced)

        assert known.get(found) == expected

    def test_the_size_tells_two_models_apart(self, sized, attributed):
        printed = sized(900)
        sized(1200)

        assert attributed(printed, "Benchy.gcode", 900) == printed.id

    def test_the_name_decides_when_no_size_matches(self, sized, attributed):
        only = sized(900)

        assert attributed(only, "Benchy.gcode", 950) == only.id

    def test_a_model_import_leaves_the_file_of_another_model(
        self, sized, printer, db_session
    ):
        asked = sized(1200)
        sized(900)

        results = job_import.import_runs(
            db_session,
            printer_id=printer.id,
            runs=[_provider_run(file_size=900)],
            model_id=asked.model_id,
        )

        assert results == []

    def test_keeps_the_size_the_printer_reports(
        self, printer, make_print_job, sized, db_session
    ):
        job = make_print_job(
            sized(900),
            printer=printer,
            remote_filename="Benchy.gcode",
            state=PrintJobState.COMPLETED,
            source="external",
            started_at=_instant(FIRST_START + 2),
            finished_at=_instant(FIRST_END + 3),
            printer_file_size=1200,
        )

        _sync(db_session, printer, [_provider_run(file_size=900)])

        assert db_session.get_one(PrintJob, job.id).printer_file_size == 900

    @pytest.mark.parametrize("filename", ["part.gcode", "part.gcode.3mf"])
    def test_attributes_a_verified_marker(
        self, make_model, make_file, attributed, filename
    ):
        revision = make_file(make_model(), filename=filename, file_type=FileType.GCODE)

        remote = f"renamed/{build_traceable_remote_filename(revision)}"

        assert attributed(revision, remote) == revision.id

    def test_refuses_a_marker_with_another_digest(self, gcode, attributed):
        assert attributed(gcode, f"Benchy__vault-f{gcode.id}-{'f' * 12}.gcode") is None

    def test_prefers_a_stored_plain_file_to_the_archive(
        self, archive, make_file, attributed, db_session
    ):
        plain = make_file(
            db_session.get_one(Model, archive.model_id),
            filename="Benchy.gcode",
            file_type=FileType.GCODE,
            version=2,
        )

        assert attributed(archive, "Benchy.gcode") == plain.id

    def test_leaves_an_archive_name_two_models_share(
        self, archive, make_model, make_file, attributed
    ):
        make_file(make_model(), filename="Benchy.gcode.3mf", file_type=FileType.GCODE)

        assert attributed(archive, "Benchy.gcode") is None

    def test_leaves_a_plain_name_another_model_stores(
        self, archive, printer, make_model, make_file, db_session
    ):
        make_file(make_model(), filename="Benchy.gcode", file_type=FileType.GCODE)

        assert _import(db_session, archive, printer, [_run()]) == []

    def test_ignores_an_archive_in_the_trash(
        self, archive, make_model, make_file, attributed
    ):
        make_file(
            make_model(),
            filename="Benchy.gcode.3mf",
            file_type=FileType.GCODE,
            deleted_at=_instant(FIRST_START),
        )

        assert attributed(archive, "Benchy.gcode") == archive.id

    def test_ignores_an_archive_that_is_not_a_revision(
        self, make_model, make_file, attributed
    ):
        project = make_file(
            make_model(), filename="Benchy.gcode.3mf", file_type=FileType.THREE_MF
        )

        assert attributed(project, "Benchy.gcode") is None

    @pytest.fixture
    def newer_archive(self, archive, make_file, db_session) -> File:
        return make_file(
            db_session.get_one(Model, archive.model_id),
            filename="Benchy.gcode.3mf",
            file_type=FileType.GCODE,
            version=2,
        )

    def test_a_model_import_takes_its_newest_archive(
        self, archive, newer_archive, printer, db_session
    ):
        [entry] = _import(db_session, archive, printer, [_run()])

        assert entry.matched_file_id == newer_archive.id

    def test_a_printer_import_refuses_to_choose_between_archives(
        self, archive, newer_archive, printer, db_session
    ):
        [result] = _sync(db_session, printer, [_provider_run()])

        assert result.file_id is None

    def test_a_manual_log_of_the_archive_counts_once(
        self, archive, printer, make_print_job, db_session
    ):
        make_print_job(
            archive,
            printer=printer,
            remote_filename="Benchy.gcode.3mf",
            state=PrintJobState.COMPLETED,
            source="manual",
            started_at=_instant(FIRST_START),
            finished_at=_instant(FIRST_END),
        )

        results = [
            _sync(db_session, printer, [_provider_run()])[0].imported for _ in range(2)
        ]

        assert results == [False, False]
        assert len(_printer_attempts(db_session, printer)) == 1

    def test_attaches_a_live_capture_of_the_extracted_file(
        self, archive, printer, make_print_job, db_session
    ):
        external_id, _ = ensure_unattributed_artifact(db_session)
        captured = make_print_job(
            db_session.get_one(File, external_id),
            printer=printer,
            remote_filename="Benchy.gcode",
            state=PrintJobState.COMPLETED,
            source="external",
            started_at=_instant(FIRST_START + 2),
            finished_at=_instant(FIRST_END + 3),
        )

        _sync(db_session, printer, [_provider_run()])

        assert [
            (job.id, job.file_id) for job in _printer_attempts(db_session, printer)
        ] == [(captured.id, archive.id)]


class TestClockChangedDuringARun:
    """The start is three days old, because the host booted without the time."""

    RUN = ProviderRun(
        filename="Benchy.gcode",
        started_at=datetime.fromtimestamp(FIRST_START - 3 * 86400, tz=UTC),
        corrected_start=datetime.fromtimestamp(FIRST_START, tz=UTC),
        finished_at=datetime.fromtimestamp(FIRST_END, tz=UTC),
        outcome=RunOutcome.COMPLETED,
        status="completed",
        run_id="000001",
        print_duration_s=540.0,
        total_duration_s=600.0,
    )

    def test_a_new_attempt_spans_the_print(self, gcode, printer, db_session):
        for _ in range(2):
            _sync(db_session, printer, [self.RUN])

        [attempt] = db_session.exec(select(ProductionAttempt)).all()
        assert (attempt.started_at, attempt.finished_at) == (
            _instant(FIRST_START),
            _instant(FIRST_END),
        )
        assert attempt.provider_started_at == _instant(FIRST_START - 3 * 86400)

    def test_the_print_seen_live_is_the_same_one(
        self, gcode, printer, make_print_job, db_session
    ):
        seen = make_print_job(
            gcode,
            printer=printer,
            remote_filename="Benchy.gcode",
            state=PrintJobState.COMPLETED,
            source="external",
            started_at=_instant(FIRST_START + 2),
            finished_at=_instant(FIRST_END + 3),
        )

        _sync(db_session, printer, [self.RUN])

        assert [job.id for job in _printer_attempts(db_session, printer)] == [seen.id]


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


def _provider_run(
    start: float = FIRST_START,
    end: float | None = FIRST_END,
    *,
    filename: str = "Benchy.gcode",
    outcome: RunOutcome = RunOutcome.COMPLETED,
    status: str = "completed",
    run_id: str | None = None,
    energy_kwh: float | None = None,
    print_duration_s: float | None = None,
    filament_used_mm: float | None = None,
    spools: tuple[RunSpools, ...] = (),
    cut_short: bool = False,
    file_size: int | None = None,
    sliced: SliceFacts = SliceFacts(),
) -> ProviderRun:
    return ProviderRun(
        filename=filename,
        started_at=datetime.fromtimestamp(start, tz=UTC),
        finished_at=None if end is None else datetime.fromtimestamp(end, tz=UTC),
        outcome=outcome,
        status=status,
        run_id=run_id,
        energy_kwh=energy_kwh,
        print_duration_s=print_duration_s,
        filament_used_mm=filament_used_mm,
        spools=spools,
        cut_short=cut_short,
        file_size=file_size,
        sliced=sliced,
    )


def _sync(session: Session, printer: Printer, runs: list[ProviderRun]):
    report = job_import.import_runs(session, printer_id=printer.id, runs=runs)
    session.expire_all()
    return report


def _printer_attempts(session: Session, printer: Printer) -> list[PrintJob]:
    return list(
        session.exec(
            select(PrintJob)
            .where(PrintJob.printer_id == printer.id)
            .order_by(col(PrintJob.started_at))
        ).all()
    )


def _failure(session: Session, job: PrintJob) -> FailureCategory | None:
    failure = session.get(PrintFailure, job.id)
    return None if failure is None else failure.category


class TestPrinterWideImport:
    """The history sync Job records every run, in the Library or not."""

    @pytest.mark.parametrize(
        "ids",
        [
            pytest.param([None, "8", "9"], id="leading"),
            pytest.param(["9", None, "8"], id="between"),
            pytest.param(["8", "9", None], id="trailing"),
        ],
    )
    def test_prefers_identified_runs_at_a_shared_start(self, db_session, printer, ids):
        runs = [_provider_run(run_id=identifier) for identifier in ids]

        results = _sync(db_session, printer, runs)
        replay = _sync(db_session, printer, runs)

        assert [result.imported for result in results] == [
            identifier is not None for identifier in ids
        ]
        assert not any(result.imported for result in replay)
        jobs = _printer_attempts(db_session, printer)
        assert sorted(job.provider_job_id for job in jobs) == ["8", "9"]

    def test_recognizes_an_octoprint_run_recorded_without_its_folder(
        self, db_session, printer
    ):
        """PrintStash used to record only the name of a file in a folder."""
        printer.provider = PrinterProvider.OCTOPRINT
        db_session.add(printer)
        db_session.commit()
        _sync(db_session, printer, [_provider_run(filename="benchy.gcode")])

        [result] = _sync(
            db_session, printer, [_provider_run(filename="boats/benchy.gcode")]
        )

        assert result.imported is False
        assert len(_printer_attempts(db_session, printer)) == 1

    @pytest.mark.parametrize(
        ("recorded", "error"),
        [
            pytest.param(PrintJobState.COMPLETED, None, id="watched-to-its-end"),
            pytest.param(PrintJobState.CANCELLED, None, id="seen-cancelled"),
            pytest.param(
                PrintJobState.FAILED, PROVIDER_JOB_DISAPPEARED, id="lost-from-view"
            ),
        ],
    )
    def test_recognizes_a_creality_print_by_its_start(
        self, db_session, gcode, printer, make_print_job, recorded, error
    ):
        """The live job ID is not in the history, but the start is the same."""
        printer.provider = PrinterProvider.CREALITY_LAN
        watched = make_print_job(
            gcode,
            printer=printer,
            state=recorded,
            source="external",
            error=error,
            provider_job_id="64f0c2",
            provider_started_at=_instant(FIRST_START),
            started_at=_instant(FIRST_START) + timedelta(hours=5),
            finished_at=_instant(FIRST_END) + timedelta(hours=5),
        )

        [result] = _sync(db_session, printer, [_provider_run()])

        assert result.imported is False
        [job] = _printer_attempts(db_session, printer)
        assert (job.id, job.provider_job_id) == (watched.id, "64f0c2")
        assert job.state is (PrintJobState.COMPLETED if error else recorded)

    @pytest.mark.parametrize("seconds", [2, 10])
    @pytest.mark.parametrize("ahead", [timedelta(), timedelta(days=1)])
    def test_recognizes_a_creality_print_whose_history_starts_later(
        self, db_session, gcode, printer, make_print_job, seconds, ahead
    ):
        printer.provider = PrinterProvider.CREALITY_LAN
        make_print_job(
            gcode,
            printer=printer,
            state=PrintJobState.CANCELLED,
            source="external",
            provider_job_id="64f0c2",
            provider_started_at=_instant(FIRST_START),
            started_at=_instant(FIRST_START) - ahead,
            finished_at=_instant(FIRST_END) - ahead,
        )
        reported = _provider_run(FIRST_START + seconds, outcome=RunOutcome.FAILED)

        _sync(db_session, printer, [reported])

        [job] = _printer_attempts(db_session, printer)
        assert job.state is PrintJobState.CANCELLED

    def test_keeps_a_creality_print_apart_from_a_quick_restart(
        self, db_session, gcode, printer, make_print_job
    ):
        printer.provider = PrinterProvider.CREALITY_LAN
        restarted = make_print_job(
            gcode,
            printer=printer,
            state=PrintJobState.COMPLETED,
            source="external",
            provider_job_id="64f0c2",
            provider_started_at=_instant(FIRST_START + 10),
            started_at=_instant(FIRST_START + 10),
            finished_at=_instant(FIRST_END),
        )
        stopped = _provider_run(end=FIRST_START + 5, outcome=RunOutcome.FAILED)

        _sync(db_session, printer, [stopped, _provider_run(FIRST_START + 10)])

        first, second = _printer_attempts(db_session, printer)
        assert (first.state, first.source) == (PrintJobState.FAILED, "printer_history")
        assert (second.id, second.state) == (restarted.id, PrintJobState.COMPLETED)

    def test_assumes_no_material_for_a_creality_length(self, db_session, printer):
        printer.provider = PrinterProvider.CREALITY_LAN
        db_session.add(printer)
        db_session.commit()

        _sync(db_session, printer, [_provider_run(filament_used_mm=3984.0)])

        [job] = _printer_attempts(db_session, printer)
        assert (job.filament_used_mm, job.filament_used_g) == (3984.0, None)

    def test_adds_only_the_length_to_a_recorded_creality_print(
        self, db_session, gcode, printer, make_print_job
    ):
        printer.provider = PrinterProvider.CREALITY_LAN
        make_print_job(
            gcode,
            printer=printer,
            state=PrintJobState.COMPLETED,
            source="external",
            provider_started_at=_instant(FIRST_START),
            started_at=_instant(FIRST_START),
            finished_at=_instant(FIRST_END),
        )

        _sync(db_session, printer, [_provider_run(filament_used_mm=3984.0)])

        [job] = _printer_attempts(db_session, printer)
        assert (job.filament_used_mm, job.filament_used_g) == (3984.0, None)

    def test_attributes_a_run_of_one_library_file(self, db_session, gcode, printer):
        [result] = _sync(db_session, printer, [_provider_run(run_id="9")])

        [job] = _printer_attempts(db_session, printer)
        assert (result.imported, result.file_id) == (True, gcode.id)
        assert (job.file_id, job.source, job.provider_job_id) == (
            gcode.id,
            "printer_history",
            "9",
        )
        assert job.provider_started_at == _instant(FIRST_START)

    def test_records_a_run_outside_the_library_as_unattributed(
        self, db_session, printer
    ):
        [result] = _sync(db_session, printer, [_provider_run(filename="mystery.gcode")])

        external_id, external_model_id = ensure_unattributed_artifact(db_session)
        [job] = _printer_attempts(db_session, printer)
        assert (result.imported, result.file_id) == (True, None)
        assert (job.file_id, job.model_id, job.remote_filename) == (
            external_id,
            external_model_id,
            "mystery.gcode",
        )
        assert job.artifact_evidence == "metadata_only"

    def test_keeps_the_spools_an_unattributed_run_reported(self, db_session, printer):
        run = _provider_run(
            filename="mystery.gcode", spools=(RunSpools("spoolman", (12,)),)
        )

        _sync(db_session, printer, [run])

        [job] = _printer_attempts(db_session, printer)
        assert _reported(db_session, job) == [("spoolman", 12, None, None)]

    def test_reports_spools_on_the_attempt_that_sent_a_vault_named_upload(
        self, db_session, gcode, printer, make_print_job
    ):
        # PrintStash uploaded the file under its Vault name, which no Library
        # filename matches: the dispatch's own attempt still takes the report.
        sent = make_print_job(
            gcode,
            printer=printer,
            state=PrintJobState.PRINTING,
            source="vault",
            remote_filename="ps-7f3a.gcode",
            started_at=_instant(FIRST_START - 2),
        )
        run = _provider_run(
            filename="ps-7f3a.gcode", spools=(RunSpools("spoolman", (12,)),)
        )

        [result] = _sync(db_session, printer, [run])

        [job] = _printer_attempts(db_session, printer)
        assert (job.id, result.imported, result.updated) == (sent.id, False, True)
        assert _reported(db_session, job) == [("spoolman", 12, None, None)]

    def test_leaves_a_filename_two_models_share_unattributed(
        self, db_session, gcode, printer, make_model, make_file
    ):
        make_file(make_model(), filename="Benchy.gcode", file_type=FileType.GCODE)

        [result] = _sync(db_session, printer, [_provider_run()])

        external_id, _ = ensure_unattributed_artifact(db_session)
        assert result.file_id is None
        assert [job.file_id for job in _printer_attempts(db_session, printer)] == [
            external_id
        ]

    def test_resync_records_nothing_twice(self, db_session, gcode, printer):
        runs = [
            _provider_run(run_id="1"),
            _provider_run(SECOND_START, SECOND_END, filename="mystery.gcode"),
        ]
        _sync(db_session, printer, runs)

        again = _sync(db_session, printer, runs)

        assert [result.imported for result in again] == [False, False]
        assert len(_printer_attempts(db_session, printer)) == 2

    def test_categorizes_a_failure_the_history_names(self, db_session, gcode, printer):
        _sync(
            db_session,
            printer,
            [_provider_run(outcome=RunOutcome.FAILED, status="klippy_shutdown")],
        )

        [job] = _printer_attempts(db_session, printer)
        assert job.state is PrintJobState.FAILED
        assert _failure(db_session, job) is FailureCategory.FIRMWARE_ERROR

    def test_keeps_the_measured_energy(self, db_session, gcode, printer):
        _sync(db_session, printer, [_provider_run(energy_kwh=0.42)])

        [job] = _printer_attempts(db_session, printer)
        assert job.energy_kwh == pytest.approx(0.42)


class TestEndToldByTheHistory:
    """The history knows when a print ended that PrintStash heard of too late."""

    LATE = timedelta(hours=2)

    @pytest.fixture
    def late(self, db_session, gcode, printer, make_print_job):
        """A print closed when the connection came back, not when it ended."""

        def build(**overrides) -> PrintJob:
            fields = {
                "state": PrintJobState.COMPLETED,
                "source": "vault",
                "provider_started_at": _instant(FIRST_START),
                "started_at": _instant(FIRST_START),
                "finished_at": _instant(FIRST_END) + self.LATE,
            }
            return make_print_job(gcode, printer=printer, **{**fields, **overrides})

        return build

    @pytest.mark.parametrize(
        "ahead", [timedelta(hours=-6), timedelta(), timedelta(hours=6)]
    )
    def test_corrects_an_end_recorded_late(self, db_session, printer, late, ahead):
        """The length of the run is kept, whatever hour the printer shows."""
        job = late(
            started_at=_instant(FIRST_START) - ahead,
            finished_at=_instant(FIRST_END) - ahead + self.LATE,
        )
        run = replace(_provider_run(), total_duration_s=600.0)

        _sync(db_session, printer, [run])

        ended = db_session.get_one(PrintJob, job.id)
        assert ended.finished_at == _instant(FIRST_END) - ahead

    def test_takes_the_end_of_a_history_without_wall_time(
        self, db_session, printer, late
    ):
        """OctoPrint's length leaves the pauses out, but its end does not."""
        job = late()

        _sync(db_session, printer, [_provider_run(print_duration_s=300.0)])

        assert db_session.get_one(PrintJob, job.id).finished_at == _instant(FIRST_END)

    @pytest.mark.parametrize(
        ("recorded", "run"),
        [
            pytest.param({}, {"end": None}, id="no-end"),
            pytest.param({}, {"cut_short": True}, id="cut-short"),
            pytest.param({"source": "manual"}, {}, id="logged-by-a-person"),
            pytest.param({"state": PrintJobState.CANCELLED}, {}, id="cancelled-here"),
            pytest.param(
                {"finished_at": _instant(FIRST_END + 10)}, {}, id="within-tolerance"
            ),
            pytest.param(
                {"finished_at": _instant(FIRST_END - 60)}, {}, id="recorded-earlier"
            ),
        ],
    )
    def test_keeps_the_recorded_end(self, db_session, printer, late, recorded, run):
        job = late(**recorded)
        kept = job.finished_at

        _sync(db_session, printer, [_provider_run(**run)])

        assert db_session.get_one(PrintJob, job.id).finished_at == kept

    @pytest.mark.parametrize(
        "late_by", [timedelta(hours=48), timedelta(seconds=10)], ids=["late", "close"]
    )
    def test_makes_an_unproven_end_known(self, db_session, printer, late, late_by):
        """The run it tells of is charged for its own ten minutes, not an estimate."""
        job = late(
            finished_at=_instant(FIRST_END) + late_by,
            finish_time_known=False,
            production_rates={
                "currency": "EUR",
                "machine_per_hour": 6,
                "material_per_kg": None,
                "slicer_seconds": 7200,
                "slicer_grams": None,
            },
        )

        _sync(db_session, printer, [_provider_run()])

        ended = db_session.get_one(PrintJob, job.id)
        attempt = db_session.exec(
            select(ProductionAttempt).where(ProductionAttempt.job_id == job.id)
        ).one()
        assert ended.finished_at == _instant(FIRST_END)
        assert ended.elapsed_known and attempt.elapsed_known
        assert ended.production_cost["machine"] == 1
        assert ended.actual_duration_s is None

    @pytest.mark.parametrize(
        "run", [{"end": None}, {"cut_short": True}], ids=["no-end", "cut-short"]
    )
    def test_leaves_an_end_unproven_that_it_does_not_tell(
        self, db_session, printer, late, run
    ):
        job = late(finish_time_known=False)

        _sync(db_session, printer, [_provider_run(**run)])

        assert not db_session.get_one(PrintJob, job.id).elapsed_known

    @pytest.mark.parametrize(
        ("run", "known"),
        [
            pytest.param({}, True, id="whole"),
            pytest.param({"end": None}, False, id="no-end"),
            pytest.param({"cut_short": True}, False, id="cut-short"),
        ],
    )
    def test_a_run_only_the_history_saw_is_known_by_its_own_times(
        self, db_session, printer, run, known
    ):
        _sync(db_session, printer, [_provider_run(**run)])

        [job] = _printer_attempts(db_session, printer)
        assert job.elapsed_known is known

    @pytest.mark.parametrize("clock", [timedelta(hours=-6), timedelta(hours=6)])
    def test_ignores_an_end_outside_the_print(self, db_session, printer, late, clock):
        """Without a wall time only the clock tells, and this one is wrong."""
        job = late(
            started_at=_instant(FIRST_START) + clock,
            finished_at=_instant(FIRST_END) + clock + self.LATE,
        )
        kept = job.finished_at

        _sync(db_session, printer, [_provider_run()])

        assert db_session.get_one(PrintJob, job.id).finished_at == kept


class TestBedOfTheLastRun:
    """A print nobody saw end leaves its part until something shows otherwise.

    Only the printer's newest run can still be on the bed, and history tells of it
    after the fact. What the printer or a person did since decides.
    """

    LATER = SECOND_END + 3600

    @pytest.fixture
    def printer(self, make_printer) -> Printer:
        return make_printer(operator_release_required=True)

    @pytest.fixture
    def recorded(self, db_session, make_print_job):
        """A job this printer already has, at the times of a run."""

        def build(printer, start, end=None, **overrides) -> PrintJob:
            file_id, _model_id = ensure_unattributed_artifact(db_session)
            overrides.setdefault("started_at", _instant(start))
            overrides.setdefault("state", PrintJobState.COMPLETED)
            overrides.setdefault("source", "external")
            overrides.setdefault("remote_filename", "mystery.gcode")
            return make_print_job(
                db_session.get_one(File, file_id),
                printer=printer,
                finished_at=None if end is None else _instant(end),
                **overrides,
            )

        return build

    @staticmethod
    def _gates(session: Session, printer: Printer) -> list[OperatorGateState]:
        return [
            job.operator_gate_state
            for job in session.exec(
                select(PrintJob)
                .where(PrintJob.printer_id == printer.id)
                .order_by(
                    func.coalesce(PrintJob.provider_started_at, PrintJob.started_at)
                )
            )
        ]

    @pytest.mark.parametrize("outcome", list(RunOutcome))
    def test_a_run_nobody_saw_holds_the_bed(self, db_session, printer, outcome):
        [result] = _sync(db_session, printer, [_provider_run(outcome=outcome)])

        [job] = _printer_attempts(db_session, printer)
        assert job.operator_gate_state is OperatorGateState.PENDING
        assert result.holds_bed_as == job.id

    @pytest.mark.parametrize(
        ("gate", "asked"),
        [
            (OperatorGateState.PENDING, OperatorGateState.NOT_REQUIRED),
            (OperatorGateState.HELD, OperatorGateState.PENDING),
            (OperatorGateState.RELEASED, OperatorGateState.PENDING),
        ],
    )
    def test_an_older_print_ended_late_leaves_the_later_answer(
        self, db_session, gcode, printer, make_print_job, recorded, gate, asked
    ):
        """Only a release still awaited covers both prints, whatever the clocks say."""
        older = make_print_job(
            gcode,
            printer=printer,
            state=PrintJobState.PRINTING,
            source="vault",
            started_at=_instant(FIRST_START),
        )
        later = recorded(
            printer,
            SECOND_START,
            SECOND_END,
            provider_started_at=_instant(SECOND_START),
            operator_gate_state=gate,
        )

        _sync(db_session, printer, [_provider_run()])

        older = db_session.get_one(PrintJob, older.id)
        assert older.state is PrintJobState.COMPLETED
        assert older.operator_gate_state is asked
        assert db_session.get_one(PrintJob, later.id).operator_gate_state is gate

    def test_only_the_newest_of_several_holds_it(self, db_session, printer):
        _sync(
            db_session,
            printer,
            [_provider_run(run_id="1"), _provider_run(SECOND_START, SECOND_END)],
        )

        assert self._gates(db_session, printer) == [
            OperatorGateState.NOT_REQUIRED,
            OperatorGateState.PENDING,
        ]

    def test_a_print_begun_with_an_old_date_can_be_the_newest(
        self, db_session, printer
    ):
        old_date = replace(
            _provider_run(SECOND_START - 3 * 86400, SECOND_END, run_id="2"),
            corrected_start=datetime.fromtimestamp(SECOND_START, tz=UTC),
        )

        _sync(db_session, printer, [old_date, _provider_run(run_id="1")])

        assert self._gates(db_session, printer) == [
            OperatorGateState.PENDING,
            OperatorGateState.NOT_REQUIRED,
        ]

    def test_a_run_first_seen_already_over_holds_it(
        self, db_session, printer, recorded
    ):
        """After a reconnect the printer repeats its last result before history."""
        recorded(
            printer,
            FIRST_START,
            FIRST_END,
            started_at=None,
            provider_job_id="9",
            provider_started_at=_instant(FIRST_START),
        )

        _sync(
            db_session,
            printer,
            [_provider_run(run_id="9", filename="mystery.gcode")],
        )

        assert self._gates(db_session, printer) == [OperatorGateState.PENDING]

    def test_a_watched_run_that_ended_unseen_holds_it(
        self, db_session, printer, recorded
    ):
        recorded(
            printer,
            FIRST_START,
            state=PrintJobState.PRINTING,
            provider_job_id="9",
            provider_started_at=_instant(FIRST_START),
        )

        _sync(
            db_session,
            printer,
            [_provider_run(run_id="9", filename="mystery.gcode")],
        )

        [job] = _printer_attempts(db_session, printer)
        assert (job.state, job.operator_gate_state) == (
            PrintJobState.COMPLETED,
            OperatorGateState.PENDING,
        )

    @pytest.mark.parametrize(
        "answer",
        [
            OperatorGateState.PENDING,
            OperatorGateState.RELEASED,
            OperatorGateState.HELD,
        ],
    )
    def test_a_run_asks_only_once(self, db_session, printer, answer):
        run = _provider_run()
        _sync(db_session, printer, [run])
        [job] = _printer_attempts(db_session, printer)
        job.operator_gate_state = answer
        db_session.commit()

        [again] = _sync(db_session, printer, [run])

        assert again.holds_bed_as is None
        assert self._gates(db_session, printer) == [answer]

    @pytest.mark.parametrize(
        "later",
        [
            pytest.param({"source": "vault"}, id="sent-by-printstash"),
            pytest.param({"source": "external"}, id="started-at-the-printer"),
            pytest.param({"source": "manual"}, id="logged-by-a-person"),
            pytest.param(
                {"state": PrintJobState.PRINTING, "source": "vault"}, id="running-now"
            ),
            pytest.param(
                {
                    "started_at": None,
                    "state": PrintJobState.CANCELLED,
                    "provider_started_at": _instant(LATER),
                },
                id="on-the-printers-clock",
            ),
        ],
    )
    def test_a_print_that_began_later_cleared_the_bed(
        self, db_session, printer, recorded, later
    ):
        ended = None if later.get("state") is PrintJobState.PRINTING else self.LATER + 1
        recorded(printer, self.LATER, ended, remote_filename="another.gcode", **later)

        _sync(db_session, printer, [_provider_run()])

        assert self._gates(db_session, printer) == [OperatorGateState.NOT_REQUIRED] * 2

    @pytest.mark.parametrize(
        ("start", "end", "other"),
        [
            pytest.param(
                FIRST_START - 900, FIRST_START - 60, {}, id="an-earlier-print"
            ),
            pytest.param(
                LATER,
                LATER,
                {"source": "vault", "state": PrintJobState.FAILED, "error": "refused"},
                id="a-start-that-never-printed",
            ),
        ],
    )
    def test_what_did_not_print_later_leaves_the_part(
        self, db_session, printer, recorded, start, end, other
    ):
        other_job = recorded(
            printer, start, end, remote_filename="another.gcode", **other
        )

        [result] = _sync(db_session, printer, [_provider_run()])

        assert result.holds_bed_as not in (None, other_job.id)

    def test_a_later_print_on_another_printer_leaves_the_part(
        self, db_session, printer, recorded, make_printer
    ):
        recorded(make_printer(name="Other"), self.LATER, self.LATER + 60)

        _sync(db_session, printer, [_provider_run()])

        assert self._gates(db_session, printer) == [OperatorGateState.PENDING]

    @pytest.mark.parametrize(
        ("decided", "gate"),
        [
            pytest.param(FIRST_START - 1, OperatorGateState.PENDING, id="before-it"),
            pytest.param(FIRST_END, OperatorGateState.PENDING, id="as-it-ended"),
            pytest.param(FIRST_END + 1, OperatorGateState.NOT_REQUIRED, id="after-it"),
        ],
    )
    def test_a_release_counts_only_after_the_run_ended(
        self, db_session, printer, recorded, decided, gate
    ):
        recorded(
            printer,
            FIRST_START - 900,
            FIRST_START - 60,
            remote_filename="another.gcode",
            operator_gate_state=OperatorGateState.RELEASED,
            operator_decided_at=_instant(decided),
        )

        _sync(db_session, printer, [_provider_run()])

        assert self._gates(db_session, printer) == [OperatorGateState.RELEASED, gate]

    @pytest.mark.parametrize(
        "earlier",
        [
            pytest.param(
                {
                    "operator_gate_state": OperatorGateState.RELEASED,
                    "operator_decided_at": _instant(LATER + 120),
                },
                id="release",
            ),
            pytest.param({"source": "vault"}, id="print"),
        ],
    )
    def test_a_slow_printer_clock_does_not_clear_the_bed(
        self, db_session, printer, recorded, make_history_sync, earlier
    ):
        """PrintStash read the history after that, and the run was not in it."""
        recorded(
            printer,
            self.LATER,
            self.LATER + 60,
            remote_filename="another.gcode",
            **earlier,
        )
        make_history_sync(printer, synced_at=_instant(self.LATER + 600))

        [result] = _sync(db_session, printer, [_provider_run()])

        assert result.holds_bed_as is not None

    def test_a_newer_run_takes_the_hold_from_an_older_one(self, db_session, printer):
        _sync(db_session, printer, [_provider_run()])

        _sync(db_session, printer, [_provider_run(SECOND_START, SECOND_END)])

        assert self._gates(db_session, printer) == [
            OperatorGateState.NOT_REQUIRED,
            OperatorGateState.PENDING,
        ]

    def test_a_newer_run_already_released_still_takes_it(
        self, db_session, printer, recorded
    ):
        _sync(db_session, printer, [_provider_run()])
        recorded(
            printer,
            SECOND_START,
            SECOND_END,
            provider_started_at=_instant(SECOND_START),
            operator_gate_state=OperatorGateState.RELEASED,
            operator_decided_at=_instant(SECOND_END - 60),
        )
        newest = _provider_run(SECOND_START, SECOND_END, filename="mystery.gcode")

        _sync(db_session, printer, [newest])

        assert self._gates(db_session, printer) == [
            OperatorGateState.NOT_REQUIRED,
            OperatorGateState.RELEASED,
        ]

    def test_a_newer_run_takes_over_the_hold_of_a_print_printstash_sent(
        self, db_session, printer, recorded
    ):
        recorded(
            printer,
            FIRST_START,
            FIRST_END,
            source="vault",
            operator_gate_state=OperatorGateState.PENDING,
        )

        _sync(db_session, printer, [_provider_run(SECOND_START, SECOND_END)])

        assert self._gates(db_session, printer) == [
            OperatorGateState.NOT_REQUIRED,
            OperatorGateState.PENDING,
        ]

    def test_a_run_whose_job_was_deleted_still_replaces_the_older_one(
        self, db_session, printer, recorded
    ):
        _sync(db_session, printer, [_provider_run()])
        purged = recorded(printer, SECOND_START, SECOND_END, provider_job_id="9")
        purged.provider_started_at = _instant(SECOND_START)
        production_attempts.record(db_session, purged)
        db_session.commit()
        db_session.delete(purged)
        db_session.commit()
        newest = _provider_run(
            SECOND_START, SECOND_END, run_id="9", filename="mystery.gcode"
        )

        [result] = _sync(db_session, printer, [newest])

        assert result.holds_bed_as is None
        assert self._gates(db_session, printer) == [OperatorGateState.NOT_REQUIRED]

    def test_a_print_a_person_logged_asks_nothing(
        self, db_session, gcode, printer, make_print_job
    ):
        make_print_job(
            gcode, printer=printer, state=PrintJobState.COMPLETED, source="manual"
        )

        _sync(db_session, printer, [_provider_run()])

        assert self._gates(db_session, printer) == [OperatorGateState.NOT_REQUIRED]

    @pytest.mark.parametrize(
        "overrides",
        [
            pytest.param({"operator_release_required": False}, id="setting-off"),
            pytest.param(
                {
                    "provider": PrinterProvider.ULTIMAKER,
                    "operator_release_required": True,
                },
                id="queue-cannot-print-there",
            ),
        ],
    )
    def test_a_printer_that_waits_for_nobody_asks_nothing(
        self, db_session, make_printer, overrides
    ):
        printer = make_printer(**overrides)

        _sync(db_session, printer, [_provider_run(run_id="9")])

        assert self._gates(db_session, printer) == [OperatorGateState.NOT_REQUIRED]

    def test_a_model_import_leaves_the_bed_to_the_sync(
        self, db_session, gcode, printer
    ):
        """It skips what the printer ran of other Models since."""
        run = _provider_run()
        job_import.import_runs(
            db_session, printer_id=printer.id, runs=[run], model_id=gcode.model_id
        )
        assert self._gates(db_session, printer) == [OperatorGateState.NOT_REQUIRED]

        _sync(db_session, printer, [run])

        assert self._gates(db_session, printer) == [OperatorGateState.PENDING]

    def test_its_cost_does_not_grow_with_the_history(
        self, db_session, printer, recorded, sql_statements
    ):
        _sync(db_session, printer, [_provider_run()])
        costs = []
        for page, older in enumerate((2, 60), start=1):
            for index in range(older):
                start = FIRST_START + page * 10_000 + index * 10
                recorded(
                    printer,
                    start,
                    start + 5,
                    operator_gate_state=OperatorGateState.RELEASED,
                    operator_decided_at=_instant(start + 6),
                )
            start = FIRST_START + page * 10_000 + 5_000
            with sql_statements.recording():
                [result] = _sync(
                    db_session, printer, [_provider_run(start, start + 60)]
                )
            assert result.holds_bed_as is not None
            costs.append((sql_statements.count, sql_statements.max_bound_parameters))

        assert costs[0] == costs[1]


class TestRecordedRunCompletion:
    """A run PrintStash saw live is completed from history, not duplicated."""

    def test_does_not_create_a_job_for_a_stale_watched_uuid(
        self, db_session, gcode, make_printer, make_print_job
    ):
        printer = make_printer(provider=PrinterProvider.ULTIMAKER)
        current = make_print_job(
            gcode,
            printer=printer,
            source="external",
            state=PrintJobState.PRINTING,
            provider_job_id="newer",
            started_at=_instant(FIRST_START),
        )

        results = job_import.import_runs(
            db_session,
            printer_id=printer.id,
            runs=[_provider_run(run_id="old")],
            recover_only=True,
        )

        assert results == []
        [job] = _printer_attempts(db_session, printer)
        assert (job.id, job.state) == (current.id, PrintJobState.PRINTING)

    @pytest.mark.parametrize("skew", [0, 900], ids=["aligned", "ahead"])
    def test_ultimaker_uuid_keeps_the_observed_file(
        self, db_session, gcode, make_printer, make_print_job, skew
    ):
        printer = make_printer(provider=PrinterProvider.ULTIMAKER)
        external_id, _ = ensure_unattributed_artifact(db_session)
        run_id = "5504ddbe-b785-4aba-8e98-e18851fe0f09"
        recorded = make_print_job(
            db_session.get_one(File, external_id),
            printer=printer,
            remote_filename="observed.gcode",
            state=PrintJobState.COMPLETED,
            source="external",
            provider_job_id=run_id,
            started_at=_instant(FIRST_START),
            finished_at=_instant(FIRST_END),
        )
        run = _provider_run(
            FIRST_START + skew,
            FIRST_END + skew,
            run_id=run_id,
            filename=gcode.original_filename,
        )

        [result] = _sync(db_session, printer, [run])
        [replay] = _sync(db_session, printer, [run])

        [job] = _printer_attempts(db_session, printer)
        assert (job.id, job.file_id, job.remote_filename) == (
            recorded.id,
            external_id,
            "observed.gcode",
        )
        assert (result.imported, result.updated, result.file_id) == (False, True, None)
        assert not replay.imported and not replay.updated
        [attempt] = db_session.exec(select(ProductionAttempt)).all()
        assert (attempt.job_id, attempt.file_id) == (recorded.id, external_id)

    def test_pairs_by_run_id_across_clock_skew(
        self, db_session, gcode, printer, make_print_job
    ):
        # Dispatch timed the attempt on PrintStash's clock, minutes off the
        # printer's; the run ID still names it.
        recorded = make_print_job(
            gcode,
            printer=printer,
            state=PrintJobState.COMPLETED,
            source="vault",
            provider_job_id="17",
            started_at=_instant(FIRST_START - 600),
            finished_at=_instant(FIRST_END - 600),
        )

        [result] = _sync(
            db_session,
            printer,
            [_provider_run(run_id="17", energy_kwh=0.3, print_duration_s=590.0)],
        )

        [job] = _printer_attempts(db_session, printer)
        assert job.id == recorded.id
        assert (result.imported, result.updated) == (False, True)
        assert (job.energy_kwh, job.actual_duration_s) == (pytest.approx(0.3), 590)
        assert job.provider_started_at == _instant(FIRST_START)

    def test_a_reused_run_id_with_another_start_is_a_new_run(
        self, db_session, gcode, printer, make_print_job
    ):
        make_print_job(
            gcode,
            printer=printer,
            state=PrintJobState.COMPLETED,
            source="vault",
            provider_job_id="17",
            provider_started_at=_instant(FIRST_START),
            started_at=_instant(FIRST_START),
            finished_at=_instant(FIRST_END),
        )

        [result] = _sync(
            db_session, printer, [_provider_run(SECOND_START, SECOND_END, run_id="17")]
        )

        assert result.imported is True
        assert len(_printer_attempts(db_session, printer)) == 2

    def test_closes_an_attempt_left_open_with_the_printed_outcome(
        self, db_session, gcode, printer, make_print_job
    ):
        # PrintStash went offline mid-print and never saw the end.
        open_job = make_print_job(
            gcode,
            printer=printer,
            state=PrintJobState.PRINTING,
            source="vault",
            started_at=_instant(FIRST_START + 3),
        )

        _sync(
            db_session,
            printer,
            [_provider_run(outcome=RunOutcome.FAILED, status="interrupted")],
        )

        [job] = _printer_attempts(db_session, printer)
        assert job.id == open_job.id
        assert job.state is PrintJobState.FAILED
        assert job.finished_at == _instant(FIRST_END)
        assert _failure(db_session, job) is FailureCategory.POWER_LOSS

    @pytest.mark.parametrize(
        "fields",
        [
            pytest.param({"state": PrintJobState.PRINTING}, id="left-open"),
            pytest.param(
                {
                    "state": PrintJobState.FAILED,
                    "error": "provider_job_disappeared",
                    "finished_at": _instant(FIRST_START + 300),
                },
                id="vanished",
            ),
        ],
    )
    def test_a_record_moonraker_left_does_not_make_a_failure(
        self, db_session, gcode, printer, make_print_job, fields
    ):
        job = make_print_job(
            gcode,
            printer=printer,
            source="vault",
            started_at=_instant(FIRST_START + 3),
            **fields,
        )
        run = _provider_run(
            outcome=RunOutcome.FAILED, status="server_exit", cut_short=True
        )

        _sync(db_session, printer, [run])

        db_session.refresh(job)
        assert (job.state, job.error) == (PrintJobState.FAILED, "print_end_unexplained")
        assert _failure(db_session, job) is None

    def test_a_record_moonraker_left_does_not_fail_an_earlier_try(
        self, db_session, gcode, printer, make_print_job
    ):
        job = make_print_job(
            gcode,
            printer=printer,
            state=PrintJobState.FAILED,
            source="vault",
            error="provider_job_disappeared",
            started_at=_instant(FIRST_START + 3),
            finished_at=_instant(FIRST_START + 300),
        )
        production_attempts.retire_for_retry(db_session, job)
        job.state = PrintJobState.QUEUED
        db_session.commit()

        run = _provider_run(
            outcome=RunOutcome.FAILED, status="server_exit", cut_short=True
        )
        _sync(db_session, printer, [run])

        attempt = db_session.exec(select(ProductionAttempt)).one()
        assert attempt.error == "print_end_unexplained"

    def test_corrects_a_run_live_tracking_lost(
        self, db_session, gcode, printer, make_print_job
    ):
        lost = make_print_job(
            gcode,
            printer=printer,
            state=PrintJobState.FAILED,
            source="vault",
            error="provider_job_disappeared",
            started_at=_instant(FIRST_START + 3),
            finished_at=_instant(FIRST_START + 300),
        )
        failure_categories.set_failure_category(
            db_session, lost.id, FailureCategory.UNKNOWN
        )
        db_session.commit()

        [result] = _sync(db_session, printer, [_provider_run()])

        job = db_session.get_one(PrintJob, lost.id)
        assert result.updated is True
        assert (job.state, job.error, job.progress) == (
            PrintJobState.COMPLETED,
            None,
            1.0,
        )
        # The attempt keeps the end PrintStash observed.
        assert job.finished_at == _instant(FIRST_START + 300)
        assert _failure(db_session, job) is None

    @pytest.mark.parametrize(
        ("state", "error", "energy_kwh", "end"),
        [
            pytest.param(PrintJobState.COMPLETED, None, None, SECOND_END, id="ended"),
            pytest.param(
                PrintJobState.FAILED,
                "provider_job_disappeared",
                0.2,
                FIRST_END,
                id="never-seen-to-end",
            ),
        ],
    )
    def test_a_record_cut_short_does_not_measure_a_print_that_went_on(
        self,
        db_session,
        gcode,
        printer,
        make_print_job,
        state,
        error,
        energy_kwh,
        end,
    ):
        """Moonraker stopped at the first end, and the print at the second."""
        job = make_print_job(
            gcode,
            printer=printer,
            state=state,
            source="vault",
            error=error,
            provider_job_id="17",
            provider_started_at=_instant(FIRST_START),
            started_at=_instant(FIRST_START),
            finished_at=_instant(SECOND_END),
        )

        _sync(
            db_session,
            printer,
            [
                _provider_run(
                    outcome=RunOutcome.FAILED,
                    status="server_exit",
                    run_id="17",
                    energy_kwh=0.2,
                    cut_short=True,
                )
            ],
        )

        attempt = db_session.exec(select(ProductionAttempt)).one()
        assert db_session.get_one(PrintJob, job.id).energy_kwh == energy_kwh
        assert attempt.energy_kwh == energy_kwh
        assert attempt.finished_at == _instant(end)

    def test_keeps_an_outcome_printstash_recorded(
        self, db_session, gcode, printer, make_print_job
    ):
        cancelled = make_print_job(
            gcode,
            printer=printer,
            state=PrintJobState.CANCELLED,
            source="vault",
            started_at=_instant(FIRST_START + 3),
            finished_at=_instant(FIRST_END),
        )

        _sync(db_session, printer, [_provider_run()])

        assert db_session.get_one(PrintJob, cancelled.id).state is (
            PrintJobState.CANCELLED
        )


class TestKnownGood:
    """Only a print PrintStash sent marks its revision, however its end is learnt."""

    @pytest.fixture
    def open_job(self, gcode, printer, make_print_job):
        def _open(**fields) -> PrintJob:
            return make_print_job(
                gcode,
                printer=printer,
                **{
                    "state": PrintJobState.PRINTING,
                    "source": "vault",
                    "started_at": _instant(FIRST_START + 3),
                    **fields,
                },
            )

        return _open

    @pytest.mark.parametrize(
        "fields",
        [
            pytest.param({}, id="history-read-first"),
            pytest.param(
                {
                    "state": PrintJobState.FAILED,
                    "error": "dispatch_outcome_unknown",
                    "started_at": None,
                    "start_requested_at": _instant(FIRST_START - 1),
                    "finished_at": _instant(FIRST_START + 30),
                },
                id="reply-lost",
            ),
            pytest.param(
                {
                    "state": PrintJobState.FAILED,
                    "error": "provider_job_disappeared",
                    "finished_at": _instant(FIRST_START + 300),
                },
                id="vanished",
            ),
        ],
    )
    def test_a_print_that_history_completes_marks_its_revision(
        self, db_session, gcode, printer, open_job, fields
    ):
        job = open_job(**fields)

        _sync(db_session, printer, [_provider_run()])

        assert db_session.get_one(PrintJob, job.id).state is PrintJobState.COMPLETED
        assert (
            db_session.get_one(File, gcode.id).revision_status
            is FileRevisionStatus.KNOWN_GOOD
        )

    def test_the_first_try_of_a_job_sent_again_marks_its_revision(
        self, db_session, gcode, printer, open_job
    ):
        job = open_job(
            state=PrintJobState.FAILED,
            error="provider_job_disappeared",
            finished_at=_instant(FIRST_START + 300),
        )
        production_attempts.retire_for_retry(db_session, job)
        job.state = PrintJobState.QUEUED
        db_session.commit()

        _sync(db_session, printer, [_provider_run()])

        assert db_session.get_one(PrintJob, job.id).state is PrintJobState.QUEUED
        assert (
            db_session.get_one(File, gcode.id).revision_status
            is FileRevisionStatus.KNOWN_GOOD
        )

    @pytest.mark.parametrize(
        "outcome", [RunOutcome.FAILED, RunOutcome.CANCELLED], ids=lambda o: o.value
    )
    def test_a_print_that_ended_badly_marks_nothing(
        self, db_session, gcode, printer, open_job, outcome
    ):
        open_job()

        _sync(db_session, printer, [_provider_run(outcome=outcome)])

        assert db_session.get_one(File, gcode.id).revision_status is None

    def test_a_disabled_setting_marks_nothing(
        self, db_session, gcode, printer, open_job
    ):
        runtime_config.set_auto_mark_known_good(db_session, False)
        db_session.commit()
        open_job()

        _sync(db_session, printer, [_provider_run()])

        assert db_session.get_one(File, gcode.id).revision_status is None

    def test_an_operators_verdict_stays(self, db_session, gcode, printer, open_job):
        gcode.revision_status = FileRevisionStatus.FAILED
        db_session.add(gcode)
        db_session.commit()
        open_job()

        _sync(db_session, printer, [_provider_run()])

        assert (
            db_session.get_one(File, gcode.id).revision_status
            is FileRevisionStatus.FAILED
        )

    def test_a_print_already_recorded_as_completed_is_not_judged_again(
        self, db_session, gcode, printer, open_job
    ):
        open_job(state=PrintJobState.COMPLETED, finished_at=_instant(FIRST_END))

        [result] = _sync(db_session, printer, [_provider_run(energy_kwh=0.3)])

        assert result.updated is True
        assert db_session.get_one(File, gcode.id).revision_status is None

    def test_a_print_started_outside_printstash_marks_nothing(
        self, db_session, gcode, printer, open_job
    ):
        open_job(source="external")

        _sync(db_session, printer, [_provider_run()])

        assert db_session.get_one(File, gcode.id).revision_status is None

    def test_a_print_only_history_knows_marks_nothing(self, db_session, gcode, printer):
        [result] = _sync(db_session, printer, [_provider_run()])

        assert (result.imported, result.file_id) == (True, gcode.id)
        assert db_session.get_one(File, gcode.id).revision_status is None


class TestSelectedDispatchHistory:
    @pytest.mark.parametrize(
        "state, requested, acknowledged, report_offset, filename, run_id",
        [
            pytest.param(
                PrintJobState.STARTED,
                True,
                True,
                3600,
                "Benchy.gcode",
                "manual",
                id="stale",
            ),
            pytest.param(
                PrintJobState.STARTED,
                True,
                True,
                -30,
                "Benchy.gcode",
                "manual",
                id="pre-command",
            ),
            pytest.param(
                PrintJobState.STARTED,
                False,
                False,
                10,
                "Benchy.gcode",
                "manual",
                id="legacy-no-request",
            ),
            pytest.param(
                PrintJobState.STARTED,
                True,
                False,
                10,
                "Benchy.gcode",
                "manual",
                id="unacknowledged",
            ),
            pytest.param(
                PrintJobState.UPLOADING,
                False,
                False,
                10,
                "Benchy.gcode",
                "manual",
                id="upload-before-command",
            ),
            pytest.param(
                PrintJobState.UPLOADING,
                True,
                False,
                10,
                "Benchy.gcode",
                "manual",
                id="upload-after-command",
            ),
            pytest.param(
                PrintJobState.QUEUED,
                False,
                False,
                10,
                "Benchy.gcode",
                "manual",
                id="queued",
            ),
            pytest.param(
                PrintJobState.STARTED,
                True,
                True,
                10,
                "benchy.gcode",
                "manual",
                id="different-case",
            ),
            pytest.param(
                PrintJobState.STARTED,
                True,
                True,
                10,
                "Benchy.gcode",
                None,
                id="missing-run-id",
            ),
        ],
    )
    def test_import_leaves_unverified_selected_dispatch_untouched(
        self,
        db_session,
        gcode,
        printer,
        make_print_job,
        state,
        requested,
        acknowledged,
        report_offset,
        filename,
        run_id,
    ):
        original = make_print_job(
            gcode,
            printer=printer,
            state=state,
            source="vault",
            spool_id=23,
            spool_selection_target="original",
            started_at=_instant(FIRST_START)
            if state is PrintJobState.STARTED
            else None,
            start_requested_at=_instant(FIRST_START) if requested else None,
            start_confirmed_at=_instant(FIRST_START + 1) if acknowledged else None,
        )
        report_start = FIRST_START + report_offset
        run = _provider_run(
            report_start, report_start + 600, filename=filename, run_id=run_id
        )

        [result] = _sync(db_session, printer, [run])

        assert (result.imported, result.updated) == (True, False)
        assert (
            original.state,
            original.provider_job_id,
            original.provider_started_at,
        ) == (
            state,
            None,
            None,
        )
        [independent] = [
            attempt
            for attempt in _printer_attempts(db_session, printer)
            if attempt.id != original.id
        ]
        assert (
            independent.source,
            independent.provider_job_id,
            independent.spool_id,
        ) == (
            "printer_history",
            run_id,
            None,
        )

    def test_import_settles_the_delayed_original_selected_dispatch(
        self, db_session, gcode, printer, make_print_job
    ):
        original = make_print_job(
            gcode,
            printer=printer,
            state=PrintJobState.STARTED,
            source="vault",
            spool_id=23,
            spool_selection_target="original",
            started_at=_instant(FIRST_START + 1),
            start_requested_at=_instant(FIRST_START),
            start_confirmed_at=_instant(FIRST_START + 1),
        )
        start, end = FIRST_START + 10, FIRST_START + 36000
        run = _provider_run(start, end, run_id="original")

        [result] = _sync(db_session, printer, [run])

        assert (result.imported, result.updated) == (False, True)
        assert (
            original.state,
            original.provider_job_id,
            original.provider_started_at,
        ) == (
            PrintJobState.COMPLETED,
            "original",
            _instant(start),
        )
        assert original.finished_at == _instant(end)

        [replayed] = _sync(db_session, printer, [run])

        assert (replayed.imported, replayed.updated) == (False, False)
        assert _printer_attempts(db_session, printer) == [original]

    def test_selected_dispatch_survives_history_path_change(
        self, db_session, gcode, printer, make_print_job
    ):
        original = make_print_job(
            gcode,
            printer=printer,
            state=PrintJobState.COMPLETED,
            source="vault",
            spool_id=23,
            spool_selection_target="original",
            provider_job_id="17",
            provider_started_at=_instant(FIRST_START),
            started_at=_instant(FIRST_START),
            finished_at=_instant(FIRST_END),
        )
        _sync(db_session, printer, [_provider_run(run_id="17", energy_kwh=0.125)])
        renamed = _provider_run(
            run_id="17", filename="archive/Benchy.gcode", energy_kwh=0.125
        )

        [result] = _sync(db_session, printer, [renamed])

        assert (result.imported, result.updated) == (False, False)
        assert _printer_attempts(db_session, printer) == [original]
        attempt = db_session.exec(select(ProductionAttempt)).one()
        assert attempt.job_id == original.id
        assert attempt.provider_energy_kwh == 0.125
        assert db_session.exec(select(SpoolConsumptionReceipt)).all() == []

    def test_import_keeps_a_reset_selected_run_id_separate(
        self, db_session, gcode, printer, make_print_job
    ):
        original = make_print_job(
            gcode,
            printer=printer,
            state=PrintJobState.COMPLETED,
            source="vault",
            spool_id=23,
            spool_selection_target="original",
            provider_job_id="reused",
            provider_started_at=_instant(FIRST_START),
            started_at=_instant(FIRST_START),
            finished_at=_instant(FIRST_START + 0.1),
        )
        start = FIRST_START + 0.5

        [result] = _sync(db_session, printer, [_provider_run(start, run_id="reused")])

        assert (result.imported, result.updated) == (True, False)
        [_, repeat] = _printer_attempts(db_session, printer)
        assert (repeat.source, repeat.provider_started_at, repeat.spool_id) == (
            "printer_history",
            _instant(start),
            None,
        )
        assert original.provider_started_at == _instant(FIRST_START)

    def test_import_recovers_a_disappeared_selected_dispatch(
        self, db_session, gcode, printer, make_print_job
    ):
        original = make_print_job(
            gcode,
            printer=printer,
            state=PrintJobState.FAILED,
            source="vault",
            spool_id=23,
            spool_selection_target="original",
            started_at=_instant(FIRST_START + 1),
            finished_at=_instant(FIRST_START + 60),
            start_requested_at=_instant(FIRST_START),
            start_confirmed_at=_instant(FIRST_START + 1),
            error="provider_job_disappeared",
        )
        start = FIRST_START + 10

        [result] = _sync(db_session, printer, [_provider_run(start, run_id="original")])

        assert (result.imported, result.updated) == (False, True)
        assert (original.state, original.error, original.provider_started_at) == (
            PrintJobState.COMPLETED,
            None,
            _instant(start),
        )
        assert original.finished_at == _instant(FIRST_START + 60)

    @pytest.mark.parametrize(
        "state, outcome, status, error",
        [
            (PrintJobState.COMPLETED, RunOutcome.COMPLETED, "completed", None),
            (PrintJobState.CANCELLED, RunOutcome.CANCELLED, "cancelled", None),
            (PrintJobState.FAILED, RunOutcome.FAILED, "klippy_shutdown", None),
            (
                PrintJobState.FAILED,
                RunOutcome.FAILED,
                "klippy_shutdown",
                "Thermal runaway",
            ),
        ],
    )
    def test_import_identifies_a_selected_terminal_attempt(
        self, db_session, gcode, printer, make_print_job, state, outcome, status, error
    ):
        original = make_print_job(
            gcode,
            printer=printer,
            state=state,
            source="vault",
            spool_id=23,
            spool_selection_target="original",
            started_at=_instant(FIRST_START + 1),
            finished_at=_instant(FIRST_END + 1),
            start_requested_at=_instant(FIRST_START),
            start_confirmed_at=_instant(FIRST_START + 1),
            filament_used_mm=0.0,
            filament_used_g=0.0,
            cost=0.25,
            error=error,
        )
        if state is PrintJobState.FAILED:
            failure_categories.set_failure_category(
                db_session, original.id, FailureCategory.UNKNOWN
            )
            db_session.commit()
        start = FIRST_START + 10
        run = _provider_run(
            start,
            run_id="original",
            outcome=outcome,
            status=status,
            filament_used_mm=1000.0,
        )

        [result] = _sync(db_session, printer, [run])
        [replayed] = _sync(db_session, printer, [run])

        assert (result.imported, result.updated) == (False, True)
        assert (replayed.imported, replayed.updated) == (False, False)
        assert _printer_attempts(db_session, printer) == [original]
        assert (
            original.state,
            original.provider_job_id,
            original.provider_started_at,
        ) == (
            state,
            "original",
            _instant(start),
        )
        assert (original.finished_at, original.filament_used_g, original.cost) == (
            _instant(FIRST_END + 1),
            0.0,
            0.25,
        )
        assert db_session.exec(select(SpoolConsumptionReceipt)).first() is None
        assert original.error == error

    @pytest.mark.parametrize(
        "acknowledged, error, observed_failure",
        [
            (False, None, True),
            (True, "dispatch_outcome_unknown", True),
            (True, "operator_confirmed_not_printed", True),
            (True, "operator_marked_failed", True),
            (False, "start_failed", False),
        ],
        ids=[
            "no-acknowledgement",
            "unresolved-dispatch",
            "operator-not-printed",
            "operator-marked-failed",
            "start-failed",
        ],
    )
    def test_import_keeps_nonphysical_failed_dispatch_separate(
        self,
        db_session,
        gcode,
        printer,
        make_print_job,
        acknowledged,
        error,
        observed_failure,
    ):
        original = make_print_job(
            gcode,
            printer=printer,
            state=PrintJobState.FAILED,
            source="vault",
            spool_id=23,
            spool_selection_target="original",
            started_at=_instant(FIRST_START + 1),
            finished_at=_instant(FIRST_END),
            start_requested_at=_instant(FIRST_START),
            error=error,
            start_confirmed_at=_instant(FIRST_START + 1) if acknowledged else None,
        )
        if observed_failure:
            failure_categories.set_failure_category(
                db_session, original.id, FailureCategory.UNKNOWN
            )
            db_session.commit()
        run = _provider_run(
            FIRST_START + 10,
            run_id="external",
            outcome=RunOutcome.FAILED,
            status="klippy_shutdown",
        )

        [result] = _sync(db_session, printer, [run])

        assert (result.imported, result.updated) == (True, False)
        assert (original.provider_job_id, original.error) == (None, error)
        assert len(_printer_attempts(db_session, printer)) == 2

    @pytest.mark.parametrize(
        "end, outcome, status",
        [
            (FIRST_END + 60, RunOutcome.COMPLETED, "completed"),
            (None, RunOutcome.COMPLETED, "completed"),
            (FIRST_END, RunOutcome.CANCELLED, "cancelled"),
        ],
        ids=["different-end", "no-end", "different-outcome"],
    )
    def test_import_keeps_conflicting_terminal_history_separate(
        self, db_session, gcode, printer, make_print_job, end, outcome, status
    ):
        original = make_print_job(
            gcode,
            printer=printer,
            state=PrintJobState.COMPLETED,
            source="vault",
            spool_id=23,
            spool_selection_target="original",
            started_at=_instant(FIRST_START + 1),
            finished_at=_instant(FIRST_END),
            start_requested_at=_instant(FIRST_START),
            start_confirmed_at=_instant(FIRST_START + 1),
        )
        run = _provider_run(
            FIRST_START + 10, end, run_id="external", outcome=outcome, status=status
        )

        [result] = _sync(db_session, printer, [run])

        assert (result.imported, result.updated) == (True, False)
        assert original.provider_job_id is None
        assert len(_printer_attempts(db_session, printer)) == 2


class TestObservedRunMeasurement:
    @pytest.mark.parametrize(
        "initial_mm", [None, 0.0], ids=["missing", "preliminary-zero"]
    )
    def test_history_updates_the_saved_measurement(
        self, db_session, gcode, printer, make_print_job, initial_mm
    ):
        build_filament_profile(
            db_session, spoolman_filament_id=17, diameter_mm=1.75, density_g_cm3=1.24
        )
        rates = JobCostRates(
            currency="USD",
            machine_per_hour=12,
            material_per_kg=30,
            slicer_seconds=600,
            slicer_grams=20,
        ).model_dump()
        job = make_print_job(
            gcode,
            printer=printer,
            state=PrintJobState.COMPLETED,
            source="vault",
            provider_job_id="17",
            provider_started_at=_instant(FIRST_START),
            started_at=_instant(FIRST_START),
            finished_at=_instant(FIRST_END),
            actual_duration_s=600,
            spool_id=23,
            spool_filament_id=17,
            spool_selection_target="original",
            filament_used_mm=initial_mm,
            filament_used_g=initial_mm,
            filament_g_effective=initial_mm,
            cost=0.25,
            production_rates=rates,
        )
        receipt = SpoolConsumptionReceipt(
            print_job_ref=job.id,
            print_job_id=job.id,
            printer_id=printer.id,
            printer_name=printer.name,
            spool_id=23,
            spool_selection_target="original",
            settings_epoch="original",
            settings_version=1,
            observed_diameter_mm=2.85,
            observed_density_g_cm3=1.5,
            state=SpoolConsumptionState.OBSERVING,
            reason=SpoolConsumptionReason.ATTEMPT_UNVERIFIED,
        )
        db_session.add(receipt)
        db_session.commit()
        job_id, receipt_id = job.id, receipt.id
        run = _provider_run(run_id="17", filament_used_mm=1000.0, energy_kwh=0.125)

        [result] = _sync(db_session, printer, [run])

        job = db_session.get_one(PrintJob, job_id)
        receipt = db_session.get_one(SpoolConsumptionReceipt, receipt_id)
        assert (
            job.filament_used_mm,
            job.filament_used_g,
            job.filament_g_effective,
        ) == (
            1000.0,
            9.57,
            9.57,
        )
        assert job.cost == 0.25
        assert job.production_rates == rates
        assert job.production_cost["material"] == 0.2871
        assert not job.production_cost["estimated"]
        assert (receipt.state, receipt.grams, receipt.physical_key) == (
            SpoolConsumptionState.NEEDS_REVIEW,
            9.57,
            None,
        )
        assert (result.imported, result.updated) == (False, True)

        [replayed] = _sync(db_session, printer, [run])

        assert (replayed.imported, replayed.updated) == (False, False)
        assert db_session.get_one(SpoolConsumptionReceipt, receipt_id).edit_version == 2
        # Replaying the same report must leave a single physical run with
        # the same mass and cost as the original spool observation.
        attempt = db_session.exec(
            select(ProductionAttempt).where(ProductionAttempt.job_id == job_id)
        ).one()
        assert attempt.provider_energy_kwh == 0.125
        assert attempt.filament_used_g == receipt.grams == 9.57
        assert attempt.production_cost["material"] == 0.2871

    def test_history_does_not_replace_a_final_zero(
        self, db_session, gcode, printer, make_print_job
    ):
        job = make_print_job(
            gcode,
            printer=printer,
            state=PrintJobState.COMPLETED,
            source="vault",
            provider_job_id="17",
            provider_started_at=_instant(FIRST_START),
            started_at=_instant(FIRST_START),
            finished_at=_instant(FIRST_END),
            spool_id=23,
            spool_selection_target="original",
            filament_used_mm=0.0,
            filament_used_g=0.0,
            filament_g_effective=0.0,
        )

        [result] = _sync(
            db_session, printer, [_provider_run(run_id="17", filament_used_mm=1000.0)]
        )

        assert (job.filament_used_mm, job.filament_used_g) == (0.0, 0.0)
        assert (result.imported, result.updated) == (False, False)
        assert db_session.exec(select(SpoolConsumptionReceipt)).first() is None


def _spools(session: Session, job_id: int | None, role: PrintSpoolRole) -> list[tuple]:
    return [
        (row.provider, row.tool_index, row.spool_id, row.spool_name)
        for row in session.exec(
            select(PrintJobSpool)
            .where(PrintJobSpool.print_job_id == job_id, PrintJobSpool.role == role)
            .order_by(col(PrintJobSpool.id))
        )
    ]


def _report_rows(session: Session, job: PrintJob) -> list[PrintJobSpool]:
    return list(
        session.exec(
            select(PrintJobSpool)
            .where(
                PrintJobSpool.print_job_id == job.id,
                PrintJobSpool.role == PrintSpoolRole.REPORTED,
            )
            .order_by(col(PrintJobSpool.id))
        )
    )


def _reported(session: Session, job: PrintJob) -> list[tuple]:
    return [
        (row.provider, row.spool_id, row.spool_name, row.spool_filament_id)
        for row in _report_rows(session, job)
    ]


@pytest.fixture
def unrelated_inventory(db_session: Session, monkeypatch: pytest.MonkeyPatch):
    runtime_config.set_spoolman_config(db_session, base_url="http://spoolman.invalid")
    runtime_config.set_spoolman_enabled(db_session, True)
    outbound = AsyncMock()
    outbound.request.return_value = httpx.Response(
        200, json=[{"id": 1, "filament": {"id": 4, "name": "PLA Red"}}]
    )
    monkeypatch.setattr(
        "app.modules.printing.spoolman.get_http_client", lambda: outbound
    )
    return outbound


class TestReportedSpools:
    def test_records_the_spools_a_run_reported(self, db_session, gcode, printer):
        _import(db_session, gcode, printer, [_run(spools={"spoolman": [12, 15]})])

        [job] = _attempts(db_session, gcode)
        assert _reported(db_session, job) == [
            ("spoolman", 12, None, None),
            ("spoolman", 15, None, None),
        ]

    def test_import_keeps_spoolman_id_without_inventory_metadata(
        self, db_session, gcode, printer, unrelated_inventory
    ):
        _import(db_session, gcode, printer, [_run(spools={"spoolman": [1]})])

        [job] = _attempts(db_session, gcode)
        assert _reported(db_session, job) == [("spoolman", 1, None, None)]

    def test_import_does_not_query_spoolman_inventory(
        self, db_session, gcode, printer, unrelated_inventory
    ):
        _import(db_session, gcode, printer, [_run(spools={"spoolman": [1]})])

        assert unrelated_inventory.request.await_args_list == []

    def test_reports_keep_each_providers_numeric_id(
        self, db_session, gcode, printer, unrelated_inventory
    ):
        _import(
            db_session, gcode, printer, [_run(spools={"spoolman": [1], "filaman": [1]})]
        )

        [job] = _attempts(db_session, gcode)
        assert _reported(db_session, job) == [
            ("spoolman", 1, None, None),
            ("filaman", 1, None, None),
        ]

    def test_reimport_keeps_reported_spool_rows_stable(
        self, db_session, gcode, printer, unrelated_inventory
    ):
        runtime_config.set_spoolman_enabled(db_session, False)
        _import(
            db_session,
            gcode,
            printer,
            [_run(spools={"spoolman": [1, 15], "filaman": [1]})],
        )
        [original] = _attempts(db_session, gcode)
        job_id = original.id
        report_ids = [row.id for row in _report_rows(db_session, original)]
        runtime_config.set_spoolman_enabled(db_session, True)

        _import(db_session, gcode, printer, [_run(spools={"spoolman": [1, 15]})])

        [job] = _attempts(db_session, gcode)
        assert job.id == job_id
        assert [row.id for row in _report_rows(db_session, job)] == report_ids
        assert _reported(db_session, job) == [
            ("spoolman", 1, None, None),
            ("spoolman", 15, None, None),
            ("filaman", 1, None, None),
        ]

    def test_separates_coincident_run_ids(self, db_session, gcode, printer):
        first = _run(
            1729927669.608702, 1729927789, job_id="000008", spools={"spoolman": [12]}
        )
        second = _run(
            1729927669.6087022, 1729927789, job_id="000009", spools={"spoolman": [15]}
        )
        report = _import(db_session, gcode, printer, [first, second, second])
        assert [entry.imported for entry in report] == [True, True, False]
        replay = _import(db_session, gcode, printer, [second, first])
        assert not any(entry.imported for entry in replay)
        jobs = _attempts(db_session, gcode)
        assert len(jobs) == 2
        assert {job.provider_job_id: _reported(db_session, job) for job in jobs} == {
            "000008": [("spoolman", 12, None, None)],
            "000009": [("spoolman", 15, None, None)],
        }

    def test_keeps_each_repeated_runs_report_apart(self, db_session, gcode, printer):
        _import(
            db_session,
            gcode,
            printer,
            [
                _run(
                    SECOND_START, SECOND_END, job_id="000001", spools={"spoolman": [15]}
                ),
                _run(job_id="000001", spools={"spoolman": [12]}),
            ],
        )

        first, second = _attempts(db_session, gcode)
        assert _reported(db_session, first) == [("spoolman", 12, None, None)]
        assert _reported(db_session, second) == [("spoolman", 15, None, None)]

    def test_reports_on_a_recorded_attempt_without_changing_its_plan(
        self, db_session, gcode, printer, make_print_job
    ):
        recorded = make_print_job(
            gcode,
            printer=printer,
            state=PrintJobState.COMPLETED,
            source="vault",
            started_at=_instant(FIRST_START - 240),
            finished_at=_instant(FIRST_END + 5),
        )
        print_spools.stage_plan(
            db_session, recorded, print_spools.plan_from_legacy(15, "PLA Blue", 5)
        )
        db_session.commit()

        report = _import(db_session, gcode, printer, [_run(spools={"spoolman": [12]})])

        [job] = _attempts(db_session, gcode)
        assert [entry.imported for entry in report] == [False]
        assert _spools(db_session, job.id, PrintSpoolRole.PLANNED) == [
            (None, None, 15, "PLA Blue")
        ]
        assert job.spool_id == 15
        assert _reported(db_session, job) == [("spoolman", 12, None, None)]

    def test_imports_a_run_whose_spool_field_is_malformed(
        self, db_session, gcode, printer
    ):
        entry = _run()
        entry["auxiliary_data"] = [{"provider": "spoolman", "name": "spool_ids"}]

        report = _import(db_session, gcode, printer, [entry])

        [job] = _attempts(db_session, gcode)
        assert [row.imported for row in report] == [True]
        assert _reported(db_session, job) == []
