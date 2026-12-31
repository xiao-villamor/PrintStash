"""The overview groups Job activity and hides unavailable Artifact context."""

from datetime import timedelta
from itertools import product

import pytest

from app.core.time import ensure_utc, utcnow
from app.db.models import DerivativeKind, DerivativeState, FileType, JobKind, JobState
from app.modules.administration.work_overview import (
    FAILED_FILE_LIMIT,
    failed_jobs,
    overview,
)
from app.modules.work.jobs import jobs


class TestFailedJobs:
    def test_lists_only_failed_jobs_newest_first(self, make_job) -> None:
        now = utcnow()
        older = make_job(state=JobState.FAILED, updated_at=now - timedelta(minutes=1))
        newer = make_job(state=JobState.FAILED, updated_at=now)
        make_job(state=JobState.COMPLETED)

        assert [job.job_id for job in failed_jobs()] == [newer.id, older.id]

    def test_tied_failures_break_by_job_id_at_the_limit(self, make_job) -> None:
        tied = utcnow()
        failed = [
            make_job(state=JobState.FAILED, updated_at=tied, id=f"job-failed-{index}")
            for index in range(4)
        ]

        listed = failed_jobs(limit=2)

        assert [job.job_id for job in listed] == [failed[3].id, failed[2].id]

    def test_is_bounded(self, make_job) -> None:
        make_job(state=JobState.FAILED)
        make_job(state=JobState.FAILED)
        make_job(state=JobState.FAILED)

        assert len(failed_jobs(limit=2)) == 2

    def test_resolves_a_failed_derivative_to_its_artifact(
        self, make_job, make_model, make_file
    ) -> None:
        model = make_model("Planning jig")
        artifact = make_file(model, filename="jig.stl")
        make_job(
            kind=JobKind.DERIVATIVES_MESH,
            state=JobState.FAILED,
            subject=f"file/{artifact.id}",
        )

        (failure,) = failed_jobs()

        assert failure.artifact is not None
        assert failure.artifact.model_id == model.id
        assert failure.artifact.model_name == "Planning jig"
        assert failure.artifact.filename == "jig.stl"

    def test_keeps_malformed_derivative_subjects_in_the_failure_list(
        self, make_job
    ) -> None:
        job = make_job(
            kind=JobKind.DERIVATIVES_MESH,
            state=JobState.FAILED,
            subject="invalid-legacy-subject",
        )

        (failure,) = failed_jobs()

        assert failure.job_id == job.id
        assert failure.artifact is None

    @pytest.mark.parametrize("trashed", ["file", "model"])
    def test_hides_trashed_artifact_context(
        self, make_model, make_file, make_job, trashed
    ):
        model = make_model(trashed=trashed == "model")
        artifact = make_file(model, filename="hidden.stl", trashed=trashed == "file")
        job = make_job(
            kind=JobKind.DERIVATIVES_MESH,
            state=JobState.FAILED,
            subject=f"file/{artifact.id}",
        )

        (failure,) = failed_jobs()

        assert failure.job_id == job.id
        assert failure.artifact is None

    def test_excludes_disabled_kinds_before_limiting(self, make_job):
        now = utcnow()
        visible = make_job(state=JobState.FAILED, updated_at=now - timedelta(minutes=1))
        make_job(kind=JobKind.DERIVATIVES_MESH, state=JobState.FAILED, updated_at=now)

        listed = failed_jobs(limit=1, excluded_kinds=[JobKind.DERIVATIVES_MESH])

        assert [job.job_id for job in listed] == [visible.id]


class TestOverview:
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

    def test_overview_omits_disabled_actionable_failures(
        self,
        db_session,
        make_system_config,
        make_model,
        make_file,
        make_derivative,
        make_job,
    ):
        make_system_config(derivatives_mesh_enabled=False)
        artifact = make_file(make_model(), filename="failed.stl")
        make_derivative(
            artifact, DerivativeKind.THUMBNAIL, state=DerivativeState.FAILED
        )
        history = make_job(
            kind=JobKind.DERIVATIVES_MESH,
            state=JobState.FAILED,
            status_json='{"error":"render_failed","retryable":true}',
        )
        result = overview()
        mesh = next(d for d in result.definitions if d.name == JobKind.DERIVATIVES_MESH)
        assert not mesh.enabled
        assert mesh.failed == 0
        assert result.failed_derivatives == 0
        assert result.failed_jobs == []
        assert jobs.get(history.id).error == "render_failed"

    def test_counts_files_apart_from_their_failed_outputs(
        self, make_model, make_file, make_derivative
    ) -> None:
        model = make_model("Kit")
        files = [make_file(model, file_type=FileType.THREE_MF) for _ in range(9)]
        outputs = (
            DerivativeKind.METADATA,
            DerivativeKind.THUMBNAIL,
            DerivativeKind.PROJECT_PROFILE,
        )
        for file, kind in product(files, outputs):
            make_derivative(file, kind, state=DerivativeState.FAILED)

        result = overview()

        assert (result.failed_files, result.failed_derivatives) == (9, 27)

    def test_names_what_failed_in_each_file(
        self, make_model, make_file, make_derivative
    ) -> None:
        model = make_model("Bracket")
        broken = make_file(model, file_type=FileType.STL, filename="broken.stl")
        make_derivative(
            broken,
            DerivativeKind.METADATA,
            state=DerivativeState.FAILED,
            failure_reason="mesh_unreadable",
        )
        make_derivative(broken, DerivativeKind.THUMBNAIL, state=DerivativeState.READY)

        [detail] = overview().failed_file_details

        assert detail.model_dump() == {
            "file_id": broken.id,
            "model_id": model.id,
            "model_name": "Bracket",
            "filename": "broken.stl",
            "operations": [
                {"kind": DerivativeKind.METADATA, "reason": "mesh_unreadable"}
            ],
        }

    def test_leaves_out_files_in_the_trash(
        self, make_model, make_file, make_derivative
    ) -> None:
        gone = make_file(make_model(trashed=True), file_type=FileType.STL)
        make_derivative(gone, DerivativeKind.METADATA, state=DerivativeState.FAILED)

        result = overview()

        assert (result.failed_files, result.failed_file_details) == (0, [])

    def test_bounds_the_listed_files(
        self, make_model, make_file, make_derivative
    ) -> None:
        model = make_model()
        for _ in range(FAILED_FILE_LIMIT + 1):
            make_derivative(
                make_file(model, file_type=FileType.STL),
                DerivativeKind.METADATA,
                state=DerivativeState.FAILED,
            )

        result = overview()

        assert result.failed_files == FAILED_FILE_LIMIT + 1
        assert len(result.failed_file_details) == FAILED_FILE_LIMIT
