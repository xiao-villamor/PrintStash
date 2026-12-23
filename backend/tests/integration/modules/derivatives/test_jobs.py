"""The derivative Jobs: one per producer group, pulled by the anti-join source.

A committed Artifact nudges every group that applies to it; the pass finds the
gap and a Job derives it. Cancelling a Job withdraws the kinds it had left
(they stay cancelled until a retry); a Job that fails outright fails the kinds
it had in flight, so none is left looking busy; a retry forgets the group's
unsuccessful rows so the source offers the Artifact again.
"""

from __future__ import annotations

import json

import pytest
from sqlmodel import Session, select

import app.modules.work as work
from app.core.time import utcnow
from app.db.models import (
    ArtifactDerivative,
    DerivativeKind,
    DerivativeState,
    FileType,
    Job,
    JobKind,
    JobState,
    LaneName,
)
from app.modules.derivatives import jobs as derivative_jobs
from app.modules.derivatives import kinds, producers
from app.modules.derivatives.kinds import subject_key
from app.modules.derivatives.source import DerivativeSource
from app.modules.work.contracts import PassSubmission
from tests.factories import content
from tests.integration.api.v1._ingest_assertions import drain_work

DEFINITIONS = {
    definition.name: definition for definition in derivative_jobs.definitions()
}


def _states(session: Session, file_id: int) -> dict[str, DerivativeState]:
    session.expire_all()
    return {
        row.kind: row.state
        for row in session.exec(
            select(ArtifactDerivative).where(ArtifactDerivative.file_id == file_id)
        ).all()
    }


def _recipes(session: Session, file_id: int) -> dict[str, tuple[DerivativeState, int]]:
    session.expire_all()
    return {
        row.kind: (row.state, row.recipe_version)
        for row in session.exec(
            select(ArtifactDerivative).where(ArtifactDerivative.file_id == file_id)
        ).all()
    }


def _job(session: Session, definition: str) -> Job:
    session.expire_all()
    job = session.exec(select(Job).where(Job.kind == definition)).first()
    assert job is not None
    return job


def _pass_sources(engine) -> list[JobKind]:
    return sorted(
        execution.submission.source
        for execution in engine.executions.values()
        if isinstance(execution.submission, PassSubmission)
    )


@pytest.fixture(autouse=True)
def enabled_preview_default(monkeypatch):
    from app.core.config import settings

    monkeypatch.setattr(settings.frozen, "derivatives_previews_enabled", True)


class TestDefinitions:
    @pytest.mark.parametrize(
        ("name", "lane"),
        [
            (JobKind.DERIVATIVES_MESH, LaneName.DERIVE_NATIVE),
            (JobKind.DERIVATIVES_GCODE, LaneName.DERIVE_LIGHT),
            (JobKind.DERIVATIVES_TOOLPATH, LaneName.DERIVE_NATIVE),
        ],
    )
    def test_each_group_runs_in_the_lane_its_cost_needs(
        self, name: str, lane: str
    ) -> None:
        # Native renders and conversions share the memory-budgeted lane; a
        # G-code header read is light.
        assert DEFINITIONS[name].lane == lane

    def test_each_group_pulls_its_own_gaps(self) -> None:
        for name, definition in DEFINITIONS.items():
            assert isinstance(definition.source, DerivativeSource)
            assert definition.source.group.definition == name


class TestDerivation:
    def test_a_committed_mesh_converges_to_its_derivatives(
        self, db_session: Session, stored
    ) -> None:
        artifact = stored("cube.stl", content.binary_stl())

        derivative_jobs.nudge_for(db_session, artifact)
        drain_work()

        # The cover pass renders the view set from the same load.
        assert _states(db_session, artifact.id) == {
            DerivativeKind.METADATA: DerivativeState.READY,
            DerivativeKind.THUMBNAIL: DerivativeState.READY,
            DerivativeKind.PREVIEWS: DerivativeState.READY,
        }
        job = _job(db_session, JobKind.DERIVATIVES_MESH)
        assert job.state == JobState.COMPLETED
        assert json.loads(job.status_json)["result"] == {
            "derivatives": {
                DerivativeKind.METADATA: "ready",
                DerivativeKind.THUMBNAIL: "ready",
                DerivativeKind.PREVIEWS: "ready",
            }
        }

    def test_a_committed_gcode_converges_to_its_derivatives(
        self, db_session: Session, stored
    ) -> None:
        artifact = stored("plate.gcode", content.gcode(marker="converges"))

        derivative_jobs.nudge_for(db_session, artifact)
        drain_work()

        assert _states(db_session, artifact.id) == {
            DerivativeKind.METADATA: DerivativeState.READY,
            DerivativeKind.THUMBNAIL: DerivativeState.SKIPPED,
        }

    def test_a_converged_library_starts_no_more_jobs(
        self, db_session: Session, stored
    ) -> None:
        artifact = stored("cube.stl", content.binary_stl())
        derivative_jobs.nudge_for(db_session, artifact)
        drain_work()

        work.nudge(JobKind.DERIVATIVES_MESH)
        drain_work()

        assert (
            len(
                db_session.exec(
                    select(Job).where(Job.kind == JobKind.DERIVATIVES_MESH)
                ).all()
            )
            == 1
        )

    def test_a_producer_crash_fails_what_it_had_in_flight(
        self, db_session: Session, stored, monkeypatch
    ) -> None:
        # The runner settles the Job as failed; the rows it began must not stay
        # "running" (the Model would show a spinner until the stale window).
        artifact = stored("cube.stl", content.binary_stl())

        def crash(*_args, **_kwargs):
            raise RuntimeError("renderer segfaulted")

        monkeypatch.setattr(producers.mesh.mesh_isolation, "generate", crash)

        work.nudge(JobKind.DERIVATIVES_MESH)
        drain_work()

        assert _job(db_session, JobKind.DERIVATIVES_MESH).state == JobState.FAILED
        states = _states(db_session, artifact.id)
        assert {
            states[DerivativeKind.METADATA],
            states[DerivativeKind.THUMBNAIL],
        } == {DerivativeState.FAILED}
        # The independent secondary group is not taken down by the primary crash.
        assert states[DerivativeKind.PREVIEWS] is DerivativeState.READY


class TestNudgeFor:
    @pytest.mark.parametrize(
        ("filename", "definitions"),
        [
            ("part.stl", [JobKind.DERIVATIVES_MESH, JobKind.DERIVATIVES_PREVIEWS]),
            ("plate.gcode", [JobKind.DERIVATIVES_GCODE]),
            ("plate.bgcode", [JobKind.DERIVATIVES_GCODE, JobKind.DERIVATIVES_TOOLPATH]),
        ],
    )
    def test_nudges_every_group_that_applies(
        self, db_session, make_model, make_file, monkeypatch, filename: str, definitions
    ) -> None:
        nudged: list[str] = []
        monkeypatch.setattr(work, "nudge", lambda name, **_: nudged.append(name))

        derivative_jobs.nudge_for(
            db_session, make_file(make_model(), filename=filename)
        )

        assert sorted(nudged) == sorted(definitions)

    @pytest.mark.parametrize("disabled", list(derivative_jobs.policy.SETTINGS))
    def test_disabled_groups_emit_no_nudge(
        self, db_session, make_model, make_file, monkeypatch, disabled
    ):
        from app.modules.derivatives.kinds import groups_for

        derivative_jobs.policy.update(
            db_session, {derivative_jobs.policy.SETTINGS[disabled]: False}
        )
        filename = "part.stl" if disabled is JobKind.DERIVATIVES_MESH else "part.bgcode"
        artifact = make_file(make_model(), filename=filename)
        nudged = []
        monkeypatch.setattr(work, "nudge", lambda name, **_: nudged.append(name))

        derivative_jobs.nudge_for(db_session, artifact)

        # Groups sharing one setting (mesh, previews, viewer STL…) disable together.
        setting = derivative_jobs.policy.SETTINGS[disabled]
        assert sorted(nudged) == sorted(
            g.definition
            for g in groups_for(artifact)
            if derivative_jobs.policy.SETTINGS[g.definition] != setting
        )


class TestNudgeWithCommit:
    def test_queues_the_groups_pass_once_the_transaction_commits(
        self, db_session, make_model, make_file, work_engine
    ) -> None:
        artifact = make_file(make_model(), filename="part.stl")
        work_engine.executions.clear()
        derivative_jobs.nudge_with_commit(db_session, artifact)
        before = _pass_sources(work_engine)

        db_session.commit()

        assert (before, _pass_sources(work_engine)) == (
            [],
            [JobKind.DERIVATIVES_MESH, JobKind.DERIVATIVES_PREVIEWS],
        )

    def test_a_rolled_back_transaction_nudges_nothing(
        self, db_session, make_model, make_file, work_engine
    ) -> None:
        artifact = make_file(make_model(), filename="part.stl")
        work_engine.executions.clear()
        derivative_jobs.nudge_with_commit(db_session, artifact)

        db_session.rollback()

        assert _pass_sources(work_engine) == []

    def test_a_disabled_group_is_not_nudged(
        self, db_session, make_model, make_file, work_engine
    ) -> None:
        derivative_jobs.policy.update(
            db_session,
            {derivative_jobs.policy.SETTINGS[JobKind.DERIVATIVES_MESH]: False},
        )
        artifact = make_file(make_model(), filename="part.stl")
        work_engine.executions.clear()
        derivative_jobs.nudge_with_commit(db_session, artifact)

        db_session.commit()

        # Previews have their own control; they stay owed only behind a cover.
        assert _pass_sources(work_engine) == [JobKind.DERIVATIVES_PREVIEWS]


class TestCancel:
    def test_withdraws_every_kind_not_yet_finished(
        self, db_session: Session, make_model, make_file, make_derivative
    ) -> None:
        artifact = make_file(make_model(), filename="part.stl")
        make_derivative(artifact, DerivativeKind.METADATA)

        DEFINITIONS[JobKind.DERIVATIVES_MESH].cancel(
            db_session, subject_key(artifact.id)
        )
        db_session.commit()

        assert _states(db_session, artifact.id) == {
            DerivativeKind.METADATA: DerivativeState.READY,
            DerivativeKind.THUMBNAIL: DerivativeState.CANCELLED,
        }

    def test_a_cancelled_artifact_is_not_offered_again(
        self, db_session: Session, make_model, make_file
    ) -> None:
        artifact = make_file(make_model(), filename="part.stl")

        DEFINITIONS[JobKind.DERIVATIVES_MESH].cancel(
            db_session, subject_key(artifact.id)
        )
        db_session.commit()

        source = DEFINITIONS[JobKind.DERIVATIVES_MESH].source
        assert source is not None
        assert source.pending(db_session, now=utcnow(), limit=10) == []

    def test_withdraws_a_3mf_at_its_own_recipes(
        self, db_session: Session, make_model, make_file
    ) -> None:
        artifact = make_file(
            make_model(), filename="part.3mf", file_type=FileType.THREE_MF
        )

        DEFINITIONS[JobKind.DERIVATIVES_MESH].cancel(
            db_session, subject_key(artifact.id)
        )
        db_session.commit()

        assert _recipes(db_session, artifact.id) == {
            DerivativeKind.METADATA: (
                DerivativeState.CANCELLED,
                kinds.THREE_MF_GEOMETRY_RECIPE,
            ),
            DerivativeKind.THUMBNAIL: (
                DerivativeState.CANCELLED,
                kinds.THREE_MF_THUMBNAIL_RECIPE,
            ),
        }

    def test_cancelling_a_trashed_artifact_does_nothing(
        self, db_session: Session, make_model, make_file
    ) -> None:
        artifact = make_file(make_model(), filename="part.stl", trashed=True)

        DEFINITIONS[JobKind.DERIVATIVES_MESH].cancel(
            db_session, subject_key(artifact.id)
        )
        db_session.commit()

        assert _states(db_session, artifact.id) == {}


class TestOnFailure:
    def test_fails_only_the_kinds_in_flight(
        self, db_session: Session, make_model, make_file, make_derivative
    ) -> None:
        artifact = make_file(make_model(), filename="part.stl")
        make_derivative(artifact, DerivativeKind.METADATA)
        make_derivative(
            artifact, DerivativeKind.THUMBNAIL, state=DerivativeState.RUNNING
        )

        DEFINITIONS[JobKind.DERIVATIVES_MESH].on_failure(
            db_session, subject_key(artifact.id), "lost"
        )
        db_session.commit()

        assert _states(db_session, artifact.id) == {
            DerivativeKind.METADATA: DerivativeState.READY,
            DerivativeKind.THUMBNAIL: DerivativeState.FAILED,
        }

    def test_fails_a_3mf_in_flight_at_its_own_recipe(
        self, db_session: Session, make_model, make_file, make_derivative
    ) -> None:
        artifact = make_file(
            make_model(), filename="part.3mf", file_type=FileType.THREE_MF
        )
        make_derivative(
            artifact, DerivativeKind.METADATA, state=DerivativeState.RUNNING
        )

        DEFINITIONS[JobKind.DERIVATIVES_MESH].on_failure(
            db_session, subject_key(artifact.id), "lost"
        )
        db_session.commit()

        assert _recipes(db_session, artifact.id) == {
            DerivativeKind.METADATA: (
                DerivativeState.FAILED,
                kinds.THREE_MF_GEOMETRY_RECIPE,
            ),
            DerivativeKind.THUMBNAIL: (
                DerivativeState.FAILED,
                kinds.THREE_MF_THUMBNAIL_RECIPE,
            ),
        }

    def test_backs_off_after_failure_before_derivation_starts(
        self, db_session: Session, make_model, make_file
    ) -> None:
        artifact = make_file(make_model(), filename="part.stl")
        definition = DEFINITIONS[JobKind.DERIVATIVES_MESH]

        definition.on_failure(db_session, subject_key(artifact.id), "lost")
        db_session.commit()

        assert definition.source is not None
        assert definition.source.pending(db_session, now=utcnow(), limit=10) == []

    def test_leaves_a_3mf_row_of_the_shared_recipe_in_flight(
        self, db_session: Session, make_model, make_file, make_derivative
    ) -> None:
        # Only this Job's own rows are its to fail; a 3MF row at the shared
        # mesh recipe belongs to an execution from before the recipe split.
        artifact = make_file(
            make_model(), filename="part.3mf", file_type=FileType.THREE_MF
        )
        earlier = make_derivative(
            artifact,
            DerivativeKind.METADATA,
            recipe_version=kinds.MESH_GEOMETRY_RECIPE,
            state=DerivativeState.RUNNING,
        )

        DEFINITIONS[JobKind.DERIVATIVES_MESH].on_failure(
            db_session, subject_key(artifact.id), "lost"
        )
        db_session.commit()

        db_session.refresh(earlier)
        assert earlier.state is DerivativeState.RUNNING

    def test_a_failure_for_a_purged_artifact_changes_nothing(
        self, db_session: Session, make_model, make_file, make_derivative
    ) -> None:
        artifact = make_file(make_model(), filename="part.stl")
        make_derivative(
            artifact, DerivativeKind.METADATA, state=DerivativeState.RUNNING
        )
        purged = artifact.id + 1

        DEFINITIONS[JobKind.DERIVATIVES_MESH].on_failure(
            db_session, subject_key(purged), "lost"
        )
        db_session.commit()

        assert _states(db_session, artifact.id) == {
            DerivativeKind.METADATA: DerivativeState.RUNNING
        }


class TestRetry:
    def test_forgets_the_groups_unsuccessful_rows(
        self, db_session: Session, make_model, make_file, make_derivative
    ) -> None:
        artifact = make_file(make_model(), filename="plate.bgcode")
        make_derivative(artifact, DerivativeKind.METADATA)
        make_derivative(
            artifact, DerivativeKind.THUMBNAIL, state=DerivativeState.CANCELLED
        )
        make_derivative(
            artifact,
            DerivativeKind.TOOLPATH,
            state=DerivativeState.FAILED,
            exhausted=True,
        )

        assert DEFINITIONS[JobKind.DERIVATIVES_GCODE].retry(
            db_session, subject_key(artifact.id)
        )
        db_session.commit()

        # The toolpath belongs to another group; its retry is its own.
        assert _states(db_session, artifact.id) == {
            DerivativeKind.METADATA: DerivativeState.READY,
            DerivativeKind.TOOLPATH: DerivativeState.FAILED,
        }

    def test_forgets_a_3mf_failure_at_its_own_recipe(
        self, db_session: Session, make_model, make_file, make_derivative
    ) -> None:
        artifact = make_file(
            make_model(), filename="part.3mf", file_type=FileType.THREE_MF
        )
        make_derivative(artifact, DerivativeKind.METADATA)
        make_derivative(
            artifact,
            DerivativeKind.THUMBNAIL,
            state=DerivativeState.FAILED,
            exhausted=True,
        )

        assert DEFINITIONS[JobKind.DERIVATIVES_MESH].retry(
            db_session, subject_key(artifact.id)
        )
        db_session.commit()

        assert _states(db_session, artifact.id) == {
            DerivativeKind.METADATA: DerivativeState.READY
        }

    def test_a_trashed_artifact_cannot_be_retried(
        self, db_session: Session, make_model, make_file
    ) -> None:
        artifact = make_file(make_model(), filename="part.stl", trashed=True)

        assert not DEFINITIONS[JobKind.DERIVATIVES_MESH].retry(
            db_session, subject_key(artifact.id)
        )


class TestProducerAdmission:
    @pytest.mark.parametrize("definition", list(DEFINITIONS))
    def test_a_disable_after_step_admission_settles_orphaned_attempts(
        self,
        request,
        db_session,
        make_model,
        make_file,
        make_derivative,
        make_job,
        definition,
    ):
        from app.db.models import WorkPriority
        from app.modules.derivatives import policy
        from app.modules.derivatives.kinds import group
        from app.modules.work.runner import ExecutionContext

        if definition is JobKind.DERIVATIVES_VIEWER_MESH:
            # The group owes viewer meshes only where the encoder is installed.
            request.getfixturevalue("native_viewer_mesh")
        artifact = make_file(
            make_model(),
            filename={
                JobKind.DERIVATIVES_MESH: "part.stl",
                JobKind.DERIVATIVES_PREVIEWS: "part.stl",
                JobKind.DERIVATIVES_GCODE: "part.bgcode",
                JobKind.DERIVATIVES_TOOLPATH: "part.bgcode",
                JobKind.DERIVATIVES_VIEWER_STL: "part.3mf",
                JobKind.DERIVATIVES_VIEWER_MESH: "part.stl",
                JobKind.DERIVATIVES_PLATES: "part.3mf",
                JobKind.DERIVATIVES_PROJECT_PROFILE: "part.3mf",
                JobKind.DERIVATIVES_CANONICAL_3MF: "part.stl",
                JobKind.DERIVATIVES_PROJECT_CONVERSION: "part.3mf",
            }[definition],
            # An on-demand group derives only for a requested Artifact.
            **(
                {group(definition).demand: utcnow()} if group(definition).demand else {}
            ),
        )
        derivative_group = group(definition)
        rows = [
            make_derivative(artifact, kind, state=DerivativeState.RUNNING, attempts=2)
            for kind in derivative_group.kinds
        ]
        job = make_job(
            kind=definition,
            state=JobState.RUNNING,
            subject=subject_key(artifact.id),
            attempts=1,
        )
        context = ExecutionContext(
            job.id,
            definition,
            job.subject_key,
            WorkPriority.BACKFILL,
            "admitted",
            1,
            execution_epoch=job.execution_epoch,
        )
        assert DEFINITIONS[definition].admission(db_session) is None
        policy.update(db_session, {policy.SETTINGS[definition]: False})

        # Execute the real producer after the earlier step admission. Its final
        # transaction observes the disable; the step must settle the attempt.
        DEFINITIONS[definition].steps[0].fn(context)

        db_session.expire_all()
        assert job.state is JobState.CANCELLED
        status = json.loads(job.status_json)
        assert status["error"] == "derivative_group_disabled"
        assert status["retryable"] is False
        for row in rows:
            assert row.state is DerivativeState.FAILED
            assert row.failure_reason == "derivative_group_disabled"
            assert row.attempts == 2
            assert row.next_attempt_at is not None


class TestMeshContinuationCancellation:
    @pytest.mark.parametrize("authority", ["current", "replaced", "standalone"])
    def test_withdraws_only_current_pending_input(
        self,
        db_session,
        make_model,
        make_file,
        make_derivative,
        make_job,
        make_mesh_continuation,
        authority,
    ):
        from app.db.models import JobState, MeshFingerprintContinuation

        artifact = make_file(make_model(), filename="part.stl")
        make_derivative(artifact, DerivativeKind.METADATA)
        make_derivative(artifact, DerivativeKind.THUMBNAIL)
        job = (
            None
            if authority == "standalone"
            else make_job(
                kind=JobKind.DERIVATIVES_MESH,
                state=JobState.RUNNING,
                subject=subject_key(artifact.id),
                attempts=1,
            )
        )
        pending = make_mesh_continuation(artifact, job=job)
        token = pending.token
        if authority == "replaced":
            job.execution_epoch = "replacement-epoch"
            db_session.add(job)
            db_session.commit()
        DEFINITIONS[JobKind.DERIVATIVES_MESH].cancel(
            db_session, subject_key(artifact.id)
        )
        db_session.commit()
        db_session.expire_all()
        current = db_session.get(MeshFingerprintContinuation, artifact.id)
        if authority == "replaced":
            assert current is not None and current.token == token
        else:
            assert current is None
        assert _states(db_session, artifact.id) == {
            DerivativeKind.METADATA: DerivativeState.READY,
            DerivativeKind.THUMBNAIL: DerivativeState.READY,
        }
