"""DuckDB projection preserves committed facts across replay and deletion."""

import subprocess
import sys
from datetime import UTC, datetime, timedelta

import duckdb
import pytest
from sqlalchemy import delete

from app.core.telemetry_sampling import DEFAULT_TELEMETRY_INTERVAL
from app.db.models import PrintJob, PrintJobState
from app.modules.analytics.duckdb_projection import (
    REPLAYED_RECORDS_LIMIT,
    connect,
    project_print_jobs,
    projected_monthly_totals,
    projection_matches,
    rebuild_print_projection,
)
from app.modules.analytics.monthly_prints import monthly_printer_totals
from app.modules.analytics.outbox import pending_print_jobs
from app.modules.analytics.telemetry import (
    TelemetryPrinterState,
    TelemetrySample,
    append_duckdb,
)
from tests.paths import BACKEND_DIR


class TestProjectPrintJobs:
    def test_locks_external_access_configuration(self, tmp_path):
        with connect(tmp_path / "analytics.duckdb") as stored:
            assert stored.execute(
                "SELECT current_setting('enable_external_access'), "
                "current_setting('autoinstall_known_extensions'), "
                "current_setting('autoload_known_extensions')"
            ).fetchone() == (False, False, False)
            with pytest.raises(duckdb.InvalidInputException, match="configuration"):
                stored.execute("SET TimeZone = 'UTC'")

    def test_projects_the_same_monthly_totals(
        self, db_session, make_model, make_file, make_printer, make_print_job, tmp_path
    ):
        make_print_job(
            make_file(make_model()),
            printer=make_printer(),
            state=PrintJobState.COMPLETED,
            finished_at=datetime(2026, 1, 15),
            cost=2.5,
            filament_g_effective=25,
        )
        path = tmp_path / "analytics.duckdb"

        assert project_print_jobs(db_session, path) == 1
        db_session.commit()

        assert projected_monthly_totals(path) == monthly_printer_totals(db_session)
        assert pending_print_jobs(db_session) == []

    def test_verifies_a_dispatch_that_never_printed(
        self, db_session, make_model, make_file, make_print_job, tmp_path
    ):
        job = make_print_job(
            make_file(make_model()),
            state=PrintJobState.FAILED,
            dispatch_attempts=3,
            start_requested_at=None,
            finished_at=datetime(2026, 1, 15),
        )
        path = tmp_path / "analytics.duckdb"
        rebuild_print_projection(db_session, path)

        project_print_jobs(db_session, path)
        db_session.commit()

        with connect(path) as stored:
            assert stored.execute(
                "SELECT id, state, dispatch_ended_at FROM print_job"
            ).fetchall() == [(job.id, None, datetime(2026, 1, 15))]
        assert projection_matches(db_session, path)
        assert projected_monthly_totals(path) == []

    def test_replays_without_double_counting(
        self, db_session, make_model, make_file, make_print_job, tmp_path
    ):
        make_print_job(make_file(make_model()), state=PrintJobState.COMPLETED, cost=2.5)
        path = tmp_path / "analytics.duckdb"

        project_print_jobs(db_session, path)
        db_session.rollback()
        project_print_jobs(db_session, path)
        db_session.commit()

        [month] = projected_monthly_totals(path)
        assert month.completed == 1
        assert month.total_cost == 2.5

    def test_removes_a_deleted_job_from_the_report(
        self, db_session, make_model, make_file, make_print_job, tmp_path
    ):
        job = make_print_job(make_file(make_model()), state=PrintJobState.COMPLETED)
        path = tmp_path / "analytics.duckdb"
        project_print_jobs(db_session, path)
        db_session.commit()
        db_session.execute(delete(PrintJob).where(PrintJob.id == job.id))
        db_session.commit()

        project_print_jobs(db_session, path)
        db_session.commit()

        assert projected_monthly_totals(path) == []

    def test_reflects_a_trashed_parent(
        self,
        db_session,
        make_collection,
        make_model,
        make_file,
        make_print_job,
        tmp_path,
    ):
        collection = make_collection()
        file = make_file(make_model(collection_id=collection.id))
        make_print_job(file, state=PrintJobState.COMPLETED)
        path = tmp_path / "analytics.duckdb"
        project_print_jobs(db_session, path)
        db_session.commit()
        collection.deleted_at = datetime(2026, 1, 15)
        db_session.commit()

        project_print_jobs(db_session, path)
        db_session.commit()

        assert projected_monthly_totals(path) == []

    def test_rolls_back_fact_updates_if_the_monthly_summary_write_fails(
        self, db_session, make_model, make_file, make_print_job, tmp_path
    ):
        job = make_print_job(
            make_file(make_model()), state=PrintJobState.COMPLETED, cost=2.5
        )
        path = tmp_path / "analytics.duckdb"
        project_print_jobs(db_session, path)
        db_session.commit()
        job.cost = 7
        db_session.commit()
        with connect(path) as stored:
            stored.execute("ALTER TABLE print_job_monthly ADD COLUMN extra VARCHAR")

        with pytest.raises(duckdb.BinderException):
            project_print_jobs(db_session, path)

        with connect(path) as stored:
            assert stored.execute("SELECT cost FROM print_job").fetchone() == (2.5,)
            assert stored.execute(
                "SELECT total_cost FROM print_job_monthly"
            ).fetchone() == (2.5,)

    def test_a_parallel_cursor_sees_only_committed_rows(self, tmp_path):
        path = tmp_path / "analytics.duckdb"
        with connect(path) as writer:
            writer.execute("CREATE TABLE example (value INT)")
            writer.begin()
            writer.execute("INSERT INTO example VALUES (7)")
            with connect(path) as reader:
                assert reader.execute("SELECT value FROM example").fetchone() is None
                writer.commit()
                assert reader.execute("SELECT value FROM example").fetchone() == (7,)

    def test_folds_a_log_left_by_an_unclean_exit_into_the_file(self, tmp_path):
        # A process that stops without checkpointing leaves its writes in the
        # log, which every later open would replay before its first read.
        path = tmp_path / "analytics.duckdb"
        subprocess.run(
            [
                sys.executable,
                "-c",
                "import duckdb, os, sys\n"
                "engine = duckdb.connect(sys.argv[1])\n"
                "engine.execute('CREATE TABLE example AS SELECT range AS value"
                " FROM range(50000)')\n"
                "os._exit(0)",
                str(path),
            ],
            check=True,
        )
        wal = path.with_name(f"{path.name}.wal")
        assert wal.exists()

        with connect(path) as stored:
            assert stored.execute("SELECT count(*) FROM example").fetchone() == (50000,)
            assert not wal.exists()

    def test_reads_a_replayed_log_when_the_checkpoint_fails(self, tmp_path):
        path = tmp_path / "analytics.duckdb"
        subprocess.run(
            [
                sys.executable,
                "-c",
                "import duckdb, os, sys\n"
                "engine = duckdb.connect(sys.argv[1])\n"
                "engine.execute('CREATE TABLE example AS SELECT range AS value"
                " FROM range(50000)')\n"
                "os._exit(0)",
                str(path),
            ],
            check=True,
        )

        read = subprocess.run(
            [
                sys.executable,
                "-c",
                "import resource, signal, sys\n"
                "from pathlib import Path\n"
                "from app.modules.analytics.duckdb_projection import connect\n"
                "path = Path(sys.argv[1])\n"
                "signal.signal(signal.SIGXFSZ, signal.SIG_IGN)\n"
                "full = path.stat().st_size\n"
                "resource.setrlimit(resource.RLIMIT_FSIZE, (full, full))\n"
                "with connect(path) as stored:\n"
                "    print(*stored.execute('SELECT count(*) FROM example').fetchone())",
                str(path),
            ],
            check=True,
            cwd=BACKEND_DIR,
            capture_output=True,
            text=True,
        )

        assert read.stdout.splitlines()[-1] == "50000"
        assert "could not checkpoint" in read.stdout
        assert path.with_name(f"{path.name}.wal").exists()

    def test_reads_older_projections_without_a_monthly_table(
        self, db_session, make_model, make_file, make_print_job, tmp_path
    ):
        make_print_job(make_file(make_model()), state=PrintJobState.COMPLETED, cost=2.5)
        path = tmp_path / "analytics.duckdb"
        project_print_jobs(db_session, path)
        with connect(path) as stored:
            stored.execute("DROP TABLE print_job_monthly")

        [row] = projected_monthly_totals(path)

        assert row.total_cost == 2.5

    def test_rejects_a_database_without_a_fact_table(self, db_session, tmp_path):
        from app.modules.analytics.duckdb_projection import projection_matches

        path = tmp_path / "analytics.duckdb"
        with connect(path):
            pass

        assert projection_matches(db_session, path) is False

    def test_moves_a_print_out_of_its_previous_month(
        self, db_session, make_model, make_file, make_printer, make_print_job, tmp_path
    ):
        job = make_print_job(
            make_file(make_model()),
            printer=make_printer(),
            state=PrintJobState.COMPLETED,
            finished_at=datetime(2026, 1, 15),
        )
        path = tmp_path / "analytics.duckdb"
        project_print_jobs(db_session, path)
        db_session.commit()
        job.finished_at = datetime(2026, 3, 15)
        db_session.add(job)
        db_session.commit()

        project_print_jobs(db_session, path)
        db_session.commit()

        assert projected_monthly_totals(path) == monthly_printer_totals(db_session)
        assert [month.month.month for month in projected_monthly_totals(path)] == [3]


def _log_size(path):
    log = path.with_name(f"{path.name}.wal")
    return log.stat().st_size if log.exists() else 0


def _append_sample(path, printers, at):
    append_duckdb(
        path,
        [
            TelemetrySample(
                printer_id,
                at,
                TelemetryPrinterState.PRINTING,
                None,
                215.0,
                60.0,
                None,
                0.4,
                1.0,
                1.0,
            )
            for printer_id in range(1, printers + 1)
        ],
        90,
        interval=DEFAULT_TELEMETRY_INTERVAL,
        at=at,
    )


class TestWriteLog:
    @pytest.mark.parametrize("printers", [1, 10, 50])
    def test_a_telemetry_sample_leaves_the_database_file_untouched(
        self, tmp_path, printers
    ):
        path = tmp_path / "analytics.duckdb"
        start = datetime(2026, 1, 15, 12, tzinfo=UTC)
        _append_sample(path, printers, start)
        with connect(path) as stored:
            stored.execute("CHECKPOINT")
        database = path.read_bytes()

        for sample in range(1, 11):
            _append_sample(path, printers, start + timedelta(seconds=30 * sample))

        assert path.read_bytes() == database
        assert _log_size(path) < 10 * (8192 + 2048 * printers)
        with connect(path) as stored:
            assert stored.execute(
                "SELECT count(*) FROM printer_telemetry"
            ).fetchone() == (11 * printers,)

    def test_small_commits_never_outgrow_the_replay_limit(self, tmp_path):
        path = tmp_path / "analytics.duckdb"
        kept = longest = 0
        with connect(path) as stored:
            stored.execute("CREATE TABLE example (id INT PRIMARY KEY)")
            size = _log_size(path)
            for value in range(2 * REPLAYED_RECORDS_LIMIT):
                stored.execute("INSERT INTO example VALUES (?)", [value])
                previous, size = size, _log_size(path)
                kept = kept + 1 if size > previous else 0
                longest = max(longest, kept)

        assert 1 < longest <= REPLAYED_RECORDS_LIMIT

    def test_bulk_commits_stay_under_the_size_threshold(self, tmp_path):
        path = tmp_path / "analytics.duckdb"
        sizes = []
        with connect(path) as stored:
            stored.execute("CREATE TABLE example (id INT PRIMARY KEY, label VARCHAR)")
            for batch in range(24):
                stored.execute(
                    "INSERT INTO example SELECT range + ?, repeat('x', 1000)"
                    " FROM range(1000)",
                    [batch * 1000],
                )
                sizes.append(_log_size(path))

        assert max(sizes) < 16 * 1024 * 1024

    def test_folds_the_log_after_a_long_read_ends(self, tmp_path):
        path = tmp_path / "analytics.duckdb"
        start = datetime(2026, 1, 15, 12, tzinfo=UTC)
        _append_sample(path, 1, start)
        count = "SELECT count(*) FROM printer_telemetry"
        with connect(path) as reader:
            reader.begin()
            assert reader.execute(count).fetchone() == (1,)
            for sample in range(1, 71):
                _append_sample(path, 1, start + timedelta(seconds=30 * sample))
            held = _log_size(path)
            assert reader.execute(count).fetchone() == (1,)
            reader.commit()

        _append_sample(path, 1, start + timedelta(seconds=30 * 71))

        assert _log_size(path) < held // 10
        with connect(path) as stored:
            assert stored.execute(count).fetchone() == (72,)
