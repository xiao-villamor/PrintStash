"""One reading of Job history supplies all definitions in the work overview."""

from datetime import timedelta

from app.core.time import ensure_utc, utcnow
from app.db.models import JobKind, JobState
from app.modules.administration.work_overview import overview


class TestDefinitionActivity:
    def test_reads_finish_times_together(self, make_job, sql_statements):
        now = utcnow()
        scan = JobKind.SOURCES_SCAN
        make_job(kind=scan, state=JobState.FAILED, updated_at=now)
        make_job(
            kind=scan, state=JobState.COMPLETED, updated_at=now - timedelta(days=1)
        )
        make_job(
            kind=scan, state=JobState.QUEUED, updated_at=now + timedelta(seconds=1)
        )
        other = now + timedelta(hours=1)
        make_job(
            kind=JobKind.BACKUPS_CREATE, state=JobState.CANCELLED, updated_at=other
        )

        with sql_statements.recording():
            definitions = {d.name: d for d in overview().definitions}

        activity = definitions[scan]
        assert (activity.queued, activity.failed, activity.completed) == (1, 1, 1)
        assert activity.last_finished_at is not None
        assert ensure_utc(activity.last_finished_at) == ensure_utc(now)
        cancelled = definitions[JobKind.BACKUPS_CREATE].last_finished_at
        assert cancelled is not None
        assert ensure_utc(cancelled) == ensure_utc(other)
        assert definitions[JobKind.INGESTION_UPLOAD].last_finished_at is None
        reads = [
            statement.sql
            for statement in sql_statements.statements
            if "jobs.finished_at" in statement.sql.partition("FROM")[0]
            and "jobs.subject_key" not in statement.sql.partition("FROM")[0]
        ]
        assert len(reads) == 1
