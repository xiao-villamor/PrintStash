"""A restored queue waits for an operator, however the restore got there.

The contract sits at the point where dispatch reads its work: after a restore no
queued job is offered or claimed, and an upload the backup caught halfway is an
unknown outcome rather than a job to try again. The restore can be retried,
resumed from its journal, or start from an archive older than the hold itself.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable
from datetime import timedelta
from pathlib import Path

import pytest
from sqlmodel import Session, select

from app.core.time import ensure_utc, utcnow
from app.db.models import (
    FeedHoldReason,
    File,
    Printer,
    PrinterDispatchLease,
    PrintJob,
    PrintJobState,
    RestoreHoldReason,
    RoutingStrategy,
)
from app.db.models.types import DISPATCH_OUTCOME_UNKNOWN
from app.db.session import get_session_factory
from app.modules.backups.backup import (
    creation,
    restore,
    restore_journal,
    restore_queue,
    snapshot,
)
from app.modules.printing import dispatch_leases, restored_jobs, run_reconciliation
from app.modules.printing.jobs import DispatchSource
from app.modules.printing.printer_jobs import _claim_next_sync
from app.modules.printing.spool_usage_windows import UsageEvidence
from app.runtime.maintenance import RestoreConflictError
from tests.factories import (
    a_stored_gcode_artifact,
    build_print_job,
    build_printer,
    build_user,
)
from tests.integration._backup_harness import BackupEnv, archive_from_revision

BEFORE_THE_HOLD = "b261c83808ab"
BEFORE_ANY_HOLD = "be5cd8cdd20b"


def _queue(env: BackupEnv, **values: object) -> int:
    with env.new_session() as session:
        job = build_print_job(
            session,
            a_stored_gcode_artifact(session),
            printer=build_printer(session),
            **values,
        )
        assert job.id is not None
        return job.id


def _job(env: BackupEnv, job_id: int) -> PrintJob:
    with env.new_session() as session:
        return session.get_one(PrintJob, job_id)


def _finish(env: BackupEnv, job_id: int) -> None:
    """The print the backup does not know about."""
    with env.new_session() as session:
        job = session.get_one(PrintJob, job_id)
        job.state = PrintJobState.COMPLETED
        session.add(job)
        session.commit()


def _offered(env: BackupEnv) -> bool:
    with env.new_session() as session:
        return bool(DispatchSource().pending(session, now=utcnow(), limit=1))


def _manual(session: Session, artifact: File, printer: Printer) -> PrintJob:
    return build_print_job(session, artifact, printer=printer)


def _routed(session: Session, artifact: File, _printer: Printer) -> PrintJob:
    return build_print_job(
        session, artifact, routing_strategy=RoutingStrategy.LEAST_BUSY
    )


def _with_spool(session: Session, artifact: File, printer: Printer) -> PrintJob:
    return build_print_job(
        session,
        artifact,
        printer=printer,
        spool_id=1,
        spool_filament_id=1,
        spool_selection_target="spoolman-target-eold-v1",
    )


def _feed_held(session: Session, artifact: File, printer: Printer) -> PrintJob:
    return build_print_job(
        session, artifact, printer=printer, hold_reason=FeedHoldReason.SLOT_EMPTY
    )


class TestRestoredQueue:
    @pytest.mark.parametrize(
        "arrange",
        [_manual, _routed, _with_spool, _feed_held],
        ids=["assigned", "routed", "selected_spool", "feed_held"],
    )
    def test_holds_a_queued_job(
        self,
        backup_env: BackupEnv,
        arrange: Callable[[Session, File, Printer], PrintJob],
    ) -> None:
        with backup_env.new_session() as session:
            job_id = arrange(
                session, a_stored_gcode_artifact(session), build_printer(session)
            ).id
        assert job_id is not None
        backup = creation.create_backup()
        _finish(backup_env, job_id)

        restore.restore_backup(backup.id)

        restored = _job(backup_env, job_id)
        assert restored.state is PrintJobState.QUEUED
        assert restored.hold_reason is RestoreHoldReason.RESTORED
        assert not _offered(backup_env)
        assert _claim_next_sync() is None

    @pytest.mark.parametrize(
        "requested", [False, True], ids=["claimed", "start_requested"]
    )
    def test_reports_an_interrupted_upload_as_unknown(
        self, backup_env: BackupEnv, requested: bool
    ) -> None:
        now = utcnow()
        job_id = _queue(
            backup_env,
            state=PrintJobState.UPLOADING,
            dispatch_claimed_at=now,
            start_requested_at=now if requested else None,
        )
        backup = creation.create_backup()

        restore.restore_backup(backup.id)

        restored = _job(backup_env, job_id)
        assert restored.state is PrintJobState.FAILED
        assert restored.error == DISPATCH_OUTCOME_UNKNOWN
        assert not restored.retryable
        assert not _offered(backup_env)
        with backup_env.new_session() as session:
            lease = session.exec(select(PrinterDispatchLease)).one()
        assert (lease.printer_id, lease.job_id) == (restored.printer_id, job_id)

    def test_does_not_queue_an_expired_spool_upload_again(
        self, backup_env: BackupEnv
    ) -> None:
        """Outside a restore this claim proves the start was never sent.

        The dispatcher then queues it again. In a restored database it proves
        nothing.
        """
        claimed = utcnow() - timedelta(days=1)
        job_id = _queue(
            backup_env,
            state=PrintJobState.UPLOADING,
            dispatch_claimed_at=claimed,
            spool_id=1,
            spool_filament_id=1,
            spool_selection_target="spoolman-target-eold-v1",
        )
        with backup_env.new_session() as session:
            job = session.get_one(PrintJob, job_id)
            session.add(
                PrinterDispatchLease(
                    printer_id=job.printer_id, job_id=job_id, acquired_at=claimed
                )
            )
            session.commit()
        backup = creation.create_backup()

        restore.restore_backup(backup.id)

        restored = _job(backup_env, job_id)
        assert restored.state is PrintJobState.FAILED
        assert restored.error == DISPATCH_OUTCOME_UNKNOWN

    @pytest.mark.parametrize(
        "values",
        [
            {"state": PrintJobState.STARTED},
            {"state": PrintJobState.PRINTING, "progress": 40.0},
            {"state": PrintJobState.PAUSED, "progress": 40.0},
            {"state": PrintJobState.COMPLETED, "progress": 100.0},
            {"state": PrintJobState.CANCELLED},
            {"state": PrintJobState.FAILED, "error": "jam", "retryable": True},
        ],
        ids=["started", "printing", "paused", "completed", "cancelled", "failed"],
    )
    def test_leaves_a_started_or_finished_print_as_it_was(
        self, backup_env: BackupEnv, values: dict[str, object]
    ) -> None:
        job_id = _queue(backup_env, **values)
        before = _job(backup_env, job_id).model_dump()
        backup = creation.create_backup()

        restore.restore_backup(backup.id)

        assert _job(backup_env, job_id).model_dump() == before
        assert not _offered(backup_env)

    @pytest.mark.parametrize(
        "event", ["database_swap_intent", "database_active"], ids=["before", "after"]
    )
    def test_keeps_the_hold_when_a_restore_is_interrupted_around_the_swap(
        self, backup_env: BackupEnv, monkeypatch: pytest.MonkeyPatch, event: str
    ) -> None:
        job_id = _queue(backup_env)
        backup = creation.create_backup()
        append = restore_journal._append_restore_journal

        def lose(path: Path, entry: dict[str, object]) -> None:
            if entry.get("event") == event:
                raise OSError("power lost")
            append(path, entry)

        with monkeypatch.context() as crash:
            crash.setattr(restore_journal, "_append_restore_journal", lose)
            with pytest.raises((OSError, RestoreConflictError)):
                restore.restore_backup(backup.id)
        restore.restore_backup(backup.id)

        assert _job(backup_env, job_id).hold_reason is RestoreHoldReason.RESTORED
        assert not _offered(backup_env)

    def test_publishes_no_moment_without_the_hold(
        self, backup_env: BackupEnv, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _queue(backup_env)
        backup = creation.create_backup()
        publish = snapshot.restore_database_from_path
        published: list[str | None] = []

        def observe(source: Path, *args: object, **kwargs: object) -> object:
            with sqlite3.connect(source) as staged:
                published.extend(
                    row[0]
                    for row in staged.execute("SELECT hold_reason FROM print_jobs")
                )
            return publish(source, *args, **kwargs)

        monkeypatch.setattr(snapshot, "restore_database_from_path", observe)
        restore.restore_backup(backup.id)

        assert published == ["restored_from_backup"]

    @pytest.mark.parametrize(
        "revision", [BEFORE_THE_HOLD, BEFORE_ANY_HOLD], ids=["previous", "no_holds"]
    )
    def test_holds_the_queue_of_an_older_archive(
        self, backup_env: BackupEnv, revision: str
    ) -> None:
        job_id = _queue(backup_env)
        backup = creation.create_backup()
        archive_from_revision(backup_env, backup, revision)

        restore.restore_backup(backup.id)

        assert _job(backup_env, job_id).hold_reason is RestoreHoldReason.RESTORED
        assert not _offered(backup_env)

    def test_offers_an_ordinary_queue_after_a_backup(
        self, backup_env: BackupEnv
    ) -> None:
        job_id = _queue(backup_env)

        creation.create_backup()

        assert _job(backup_env, job_id).hold_reason is None
        assert _offered(backup_env)

    def test_a_print_the_backup_forgot_does_not_close_the_released_job(
        self, backup_env: BackupEnv
    ) -> None:
        """The printer repeats the outcome of a run no restored row carries."""
        with backup_env.new_session() as session:
            job = _manual(
                session, a_stored_gcode_artifact(session), build_printer(session)
            )
            job_id, printer_id, filename = job.id, job.printer_id, job.remote_filename
        assert job_id is not None and printer_id is not None
        backup = creation.create_backup()
        _finish(backup_env, job_id)
        forgotten = utcnow() - timedelta(hours=1)
        restore.restore_backup(backup.id)
        with backup_env.new_session() as session:
            operator = build_user(session, "restore-operator")
            released = session.get_one(PrintJob, job_id)
            assert restored_jobs.release(session, released, operator)
            session.commit()
        attempt = dispatch_leases.DispatchAttempt(job_id, 1)
        assert _claim_next_sync() == attempt
        requested = dispatch_leases.begin_start(attempt)
        with backup_env.new_session() as session:
            assert dispatch_leases.confirm_start(session, job_id, requested)
            session.commit()

        run_reconciliation.reconcile_run(
            get_session_factory(),
            run_reconciliation.RunMemory(),
            printer_id,
            "complete",
            filename,
            1.0,
            {"run_id": "00000A", "run_started_at": ensure_utc(forgotten).timestamp()},
            UsageEvidence(),
        )

        assert _job(backup_env, job_id).state is PrintJobState.STARTED


class TestHoldRestoredQueue:
    def test_changes_nothing_the_second_time(self, backup_env: BackupEnv) -> None:
        queued = _queue(backup_env)
        with backup_env.new_session() as session:
            interrupted = build_print_job(
                session,
                session.exec(select(File)).one(),
                printer=build_printer(session),
                state=PrintJobState.UPLOADING,
            ).id
        assert interrupted is not None

        restore_queue.hold_restored_queue(backup_env.db_file)
        first = [_job(backup_env, item).model_dump() for item in (queued, interrupted)]
        restore_queue.hold_restored_queue(backup_env.db_file)

        assert first == [
            _job(backup_env, item).model_dump() for item in (queued, interrupted)
        ]
