"""The derivative source: which Artifacts a group must derive, found by pulling.

Ingestion commits a bare Artifact and knows nothing about derivatives; this
source finds every gap with an anti-join against derivative rows at the current
recipes. So a recipe bump, a new kind or a "regenerate all" needs no backfill
code: the anti-join starts matching again.

A pass costs the same over a fully derived library of any size: it checks
Artifacts above its high-water mark first (a fresh upload is interactive), then
a rotating window of older ids, and never returns more than it was asked for.
"""

from __future__ import annotations

from datetime import timedelta

import pytest
from sqlalchemy import event
from sqlmodel import Session

from app.core.config import _overlay
from app.core.time import utcnow
from app.db.models import (
    SENTINEL_FILE_HASH,
    DerivativeKind,
    DerivativeRegeneration,
    DerivativeState,
    FileType,
    JobKind,
    ReconcileCursor,
    WorkPriority,
)
from app.modules.derivatives import kinds
from app.modules.derivatives import source as source_module
from app.modules.derivatives.kinds import file_id_of, group, subject_key
from app.modules.derivatives.source import DerivativeSource

MESH = DerivativeSource(group(JobKind.DERIVATIVES_MESH))


def _pending(session: Session, *, limit: int = 50, source=MESH):
    return source.pending(session, now=utcnow(), limit=limit)


def _subjects(session: Session, **kw) -> list[str]:
    return [item.subject_key for item in _pending(session, **kw)]


@pytest.fixture
def mesh(make_model, make_file):
    def build(**fields):
        return make_file(make_model(), filename="part.stl", **fields)

    return build


class TestBacklogEmpty:
    def test_proves_no_gaps_without_moving_the_scan_cursor(
        self, db_session, mesh, make_derivative
    ):
        assert MESH.backlog_empty(db_session, now=utcnow())
        artifact = mesh()
        assert not MESH.backlog_empty(db_session, now=utcnow())
        make_derivative(artifact, DerivativeKind.METADATA)
        assert not MESH.backlog_empty(db_session, now=utcnow())
        make_derivative(artifact, DerivativeKind.THUMBNAIL)
        assert MESH.backlog_empty(db_session, now=utcnow())
        assert db_session.get(ReconcileCursor, JobKind.DERIVATIVES_MESH) is None

    def test_protects_the_oldest_backfill_even_without_interactive_work(
        self, db_session, mesh
    ):
        mesh(uploaded_at=utcnow() - timedelta(days=30))
        assert not MESH.owes_interactive(db_session, now=utcnow())
        assert not MESH.backlog_empty(db_session, now=utcnow())

    @pytest.mark.parametrize("reason", ["continuation", "retry"])
    def test_a_future_deadline_still_needs_a_discovery_pass(
        self, db_session, mesh, make_derivative, make_mesh_continuation, reason
    ):
        now = utcnow()
        due = now + timedelta(minutes=3)
        file = mesh()
        make_derivative(file, DerivativeKind.METADATA)
        if reason == "continuation":
            make_derivative(file, DerivativeKind.THUMBNAIL)
            make_mesh_continuation(file, available_at=due)
        else:
            make_derivative(
                file,
                DerivativeKind.THUMBNAIL,
                state=DerivativeState.FAILED,
                next_attempt_at=due,
            )
        assert not MESH.backlog_empty(db_session, now=now)
        assert MESH.next_due(db_session, now=now) == due

    def test_defers_a_larger_library_to_normal_discovery(
        self, db_session, mesh, make_derivative, monkeypatch
    ):
        monkeypatch.setitem(_overlay, "jobs_reconcile_batch", 1)
        for _ in range(2):
            artifact = mesh()
            make_derivative(artifact, DerivativeKind.METADATA)
            make_derivative(artifact, DerivativeKind.THUMBNAIL)

        def unexpected(*args, **kwargs):
            raise AssertionError("bounded proof must not scan the full library")

        monkeypatch.setattr(source_module, "pending_predicate", unexpected)
        assert not MESH.backlog_empty(db_session, now=utcnow())


class TestOwesInteractive:
    """A read-only answer for definitions that yield to mesh work."""

    def test_a_recent_artifact_missing_outputs_is_owed(
        self, db_session: Session, mesh
    ) -> None:
        mesh()

        assert MESH.owes_interactive(db_session, now=utcnow()) is True

    def test_an_old_artifact_is_backfill_work(self, db_session: Session, mesh) -> None:
        mesh(uploaded_at=utcnow() - timedelta(days=30))

        assert MESH.owes_interactive(db_session, now=utcnow()) is False

    def test_a_fully_derived_artifact_is_not_owed(
        self, db_session: Session, mesh, make_derivative
    ) -> None:
        artifact = mesh()
        make_derivative(artifact, DerivativeKind.METADATA)
        make_derivative(artifact, DerivativeKind.THUMBNAIL)

        assert MESH.owes_interactive(db_session, now=utcnow()) is False

    def test_an_artifact_with_an_active_job_is_left_to_that_job(
        self, db_session: Session, mesh, make_job
    ) -> None:
        artifact = mesh()
        make_job(kind=JobKind.DERIVATIVES_MESH, subject=subject_key(artifact.id))

        assert MESH.owes_interactive(db_session, now=utcnow()) is False

    def test_leaves_the_scan_cursor_to_discovery(
        self, db_session: Session, mesh
    ) -> None:
        mesh()

        MESH.owes_interactive(db_session, now=utcnow())

        assert db_session.get(ReconcileCursor, JobKind.DERIVATIVES_MESH) is None


class TestPending:
    def test_rederives_gcode_metadata_without_plate_selection(
        self, db_session, make_model, make_file, make_derivative
    ) -> None:
        artifact = make_file(
            make_model(), filename="supertack.gcode", file_type=FileType.GCODE
        )
        make_derivative(artifact, DerivativeKind.METADATA, recipe_version=6)
        make_derivative(artifact, DerivativeKind.THUMBNAIL)
        source = DerivativeSource(group(JobKind.DERIVATIVES_GCODE))

        assert _subjects(db_session, source=source) == [subject_key(artifact.id)]

    def test_requeues_previously_skipped_multi_plate_metadata(
        self, db_session, make_model, make_file, make_derivative
    ) -> None:
        artifact = make_file(
            make_model(), filename="multi.gcode.3mf", file_type=FileType.GCODE
        )
        make_derivative(
            artifact,
            DerivativeKind.METADATA,
            recipe_version=kinds.GCODE_METADATA_RECIPE - 1,
            state=DerivativeState.SKIPPED,
            failure_reason="per_plate_metadata",
        )
        make_derivative(artifact, DerivativeKind.THUMBNAIL)
        source = DerivativeSource(group(JobKind.DERIVATIVES_GCODE))

        assert _subjects(db_session, source=source) == [subject_key(artifact.id)]

    @pytest.mark.parametrize(
        ("kind", "old_recipe", "other_kind"),
        [
            (DerivativeKind.METADATA, 10, DerivativeKind.THUMBNAIL),
            (DerivativeKind.THUMBNAIL, 9, DerivativeKind.METADATA),
            (DerivativeKind.METADATA, 11, DerivativeKind.THUMBNAIL),
            (DerivativeKind.THUMBNAIL, 10, DerivativeKind.METADATA),
        ],
    )
    @pytest.mark.parametrize("state", [DerivativeState.READY, DerivativeState.FAILED])
    def test_rederives_stl_outputs_from_the_previous_reader_recipe(
        self, db_session, mesh, make_derivative, kind, old_recipe, other_kind, state
    ):
        artifact = mesh()
        make_derivative(
            artifact,
            kind,
            recipe_version=old_recipe,
            state=state,
            exhausted=state is DerivativeState.FAILED,
            failure_reason="invalid_source"
            if state is DerivativeState.FAILED
            else None,
        )
        make_derivative(artifact, other_kind)

        assert _subjects(db_session) == [subject_key(artifact.id)]

    @pytest.mark.parametrize(
        "state",
        [DerivativeState.READY, DerivativeState.FAILED],
        ids=["ready", "failed"],
    )
    @pytest.mark.parametrize(
        ("file_type", "previous_recipe"),
        [
            pytest.param(FileType.STL, 17, id="stl"),
            pytest.param(FileType.THREE_MF, 19, id="3mf"),
            pytest.param(FileType.STEP, 18, id="step"),
        ],
    )
    def test_rederives_thumbnails_from_the_previous_gpu_recipe(
        self,
        db_session,
        make_file,
        make_model,
        make_derivative,
        state,
        file_type,
        previous_recipe,
    ):
        artifact = make_file(
            make_model(), filename=f"part.{file_type.value}", file_type=file_type
        )
        make_derivative(artifact, DerivativeKind.METADATA)
        make_derivative(
            artifact,
            DerivativeKind.THUMBNAIL,
            recipe_version=previous_recipe,
            state=state,
            exhausted=state is DerivativeState.FAILED,
            failure_reason="render_failed" if state is DerivativeState.FAILED else None,
        )

        assert _subjects(db_session) == [subject_key(artifact.id)]

    @pytest.mark.parametrize("previous_recipe", [1, 2])
    def test_rederives_gcode_thumbnails_from_previous_recipes(
        self, db_session, make_model, make_file, make_derivative, previous_recipe
    ):
        artifact = make_file(
            make_model(), filename="part.gcode", file_type=FileType.GCODE
        )
        make_derivative(artifact, DerivativeKind.METADATA)
        make_derivative(
            artifact, DerivativeKind.THUMBNAIL, recipe_version=previous_recipe
        )
        source = DerivativeSource(group(JobKind.DERIVATIVES_GCODE))

        assert _subjects(db_session, source=source) == [subject_key(artifact.id)]

    def test_keeps_previous_thumbnail_visible_during_recipe_backfill(
        self, db_session, mesh, make_derivative
    ):
        artifact = mesh(thumbnail_path="thumbs/previous-recipe.webp")
        metadata = make_derivative(artifact, DerivativeKind.METADATA)
        thumbnail = make_derivative(
            artifact, DerivativeKind.THUMBNAIL, recipe_version=14
        )

        assert _subjects(db_session) == [subject_key(artifact.id)]

        db_session.refresh(artifact)
        db_session.refresh(metadata)
        db_session.refresh(thumbnail)
        assert artifact.thumbnail_path == "thumbs/previous-recipe.webp"
        assert metadata.state is DerivativeState.READY
        assert metadata.recipe_version == 12
        assert thumbnail.state is DerivativeState.READY
        assert thumbnail.recipe_version == 14

    def test_rederives_previews_with_ambiguous_completeness(
        self, db_session, mesh, make_derivative
    ):
        artifact = mesh()
        make_derivative(artifact, DerivativeKind.METADATA)
        make_derivative(
            artifact,
            DerivativeKind.THUMBNAIL,
            recipe_version=7,
            output_json='{"strategy":"fallback","complete":true}',
        )

        assert _subjects(db_session) == [subject_key(artifact.id)]

    @pytest.mark.parametrize(
        ("kind", "previous_recipe", "other_kind"),
        [
            (DerivativeKind.METADATA, 8, DerivativeKind.THUMBNAIL),
            (DerivativeKind.THUMBNAIL, 7, DerivativeKind.METADATA),
        ],
    )
    def test_rederives_outputs_from_the_previous_stl_reader_recipe(
        self, db_session, mesh, make_derivative, kind, previous_recipe, other_kind
    ):
        artifact = mesh()
        make_derivative(artifact, kind, recipe_version=previous_recipe)
        make_derivative(artifact, other_kind)

        assert _subjects(db_session) == [subject_key(artifact.id)]

    @pytest.mark.parametrize(
        ("kind", "old_recipe", "other_kind"),
        [
            (DerivativeKind.METADATA, 7, DerivativeKind.THUMBNAIL),
            (DerivativeKind.THUMBNAIL, 6, DerivativeKind.METADATA),
        ],
    )
    def test_rederives_outputs_from_the_percentile_framing_recipe(
        self, db_session, mesh, make_derivative, kind, old_recipe, other_kind
    ):
        artifact = mesh()
        make_derivative(artifact, kind, recipe_version=old_recipe)
        make_derivative(artifact, other_kind)

        assert _subjects(db_session) == [subject_key(artifact.id)]

    def test_rederives_previews_from_the_axis_degeneracy_recipe(
        self, db_session, mesh, make_derivative
    ):
        artifact = mesh()
        make_derivative(artifact, DerivativeKind.METADATA)
        make_derivative(artifact, DerivativeKind.THUMBNAIL, recipe_version=5)

        subjects = _subjects(db_session)

        assert subjects == [subject_key(artifact.id)]

    def test_rederives_terminal_fingerprint_cap_refusals(
        self, db_session, mesh, make_derivative
    ):
        artifact = mesh()
        make_derivative(
            artifact,
            DerivativeKind.METADATA,
            recipe_version=6,
            state=DerivativeState.FAILED,
            exhausted=True,
            failure_reason="resource_limit",
        )
        make_derivative(
            artifact,
            DerivativeKind.THUMBNAIL,
            recipe_version=4,
            state=DerivativeState.FAILED,
            exhausted=True,
            failure_reason="resource_limit",
        )

        subjects = _subjects(db_session)

        assert subjects == [subject_key(artifact.id)]

    def test_rederives_thumbnails_from_the_unfiltered_vertex_recipe(
        self, db_session, mesh, make_derivative
    ):
        artifact = mesh()
        make_derivative(artifact, DerivativeKind.METADATA)
        make_derivative(artifact, DerivativeKind.THUMBNAIL, recipe_version=3)

        assert _subjects(db_session) == [subject_key(artifact.id)]

    def test_rederives_thumbnails_from_the_world_float32_recipe(
        self, db_session, mesh, make_derivative
    ):
        artifact = mesh()
        make_derivative(artifact, DerivativeKind.METADATA)
        make_derivative(artifact, DerivativeKind.THUMBNAIL, recipe_version=2)

        subjects = _subjects(db_session)

        assert subjects == [subject_key(artifact.id)]

    def test_a_fresh_upload_is_interactive_work(
        self, db_session: Session, mesh
    ) -> None:
        artifact = mesh()

        (item,) = _pending(db_session)

        assert item.subject_key == subject_key(artifact.id)
        assert item.priority is WorkPriority.INTERACTIVE

    def test_an_old_artifact_is_backfill(self, db_session: Session, mesh) -> None:
        mesh(uploaded_at=utcnow() - timedelta(days=30))

        (item,) = _pending(db_session)

        assert item.priority is WorkPriority.BACKFILL

    def test_a_fully_derived_artifact_needs_nothing(
        self, db_session: Session, mesh, make_derivative
    ) -> None:
        artifact = mesh()
        make_derivative(artifact, DerivativeKind.METADATA)
        make_derivative(artifact, DerivativeKind.THUMBNAIL)

        assert _pending(db_session) == []

    def test_a_3mf_at_its_own_recipes_needs_nothing(
        self, db_session: Session, make_model, make_file, make_derivative
    ) -> None:
        artifact = make_file(
            make_model(), filename="part.3mf", file_type=FileType.THREE_MF
        )
        make_derivative(artifact, DerivativeKind.METADATA)
        make_derivative(artifact, DerivativeKind.THUMBNAIL)

        assert _pending(db_session) == []

    @pytest.mark.parametrize(
        "kind",
        [DerivativeKind.METADATA, DerivativeKind.THUMBNAIL],
        ids=lambda kind: kind.value,
    )
    def test_rederives_a_step_from_the_shared_mesh_recipe(
        self, db_session: Session, make_model, make_file, make_derivative, kind
    ) -> None:
        # STEP is now tessellated at 0.05 mm; its outputs at the shared mesh
        # recipe were made from the 0.01 mm mesh.
        artifact = make_file(
            make_model(), filename="part.step", file_type=FileType.STEP
        )
        shared = {
            DerivativeKind.METADATA: kinds.MESH_GEOMETRY_RECIPE,
            DerivativeKind.THUMBNAIL: kinds.MESH_THUMBNAIL_RECIPE,
        }
        make_derivative(artifact, kind, recipe_version=shared[kind])
        make_derivative(
            artifact,
            DerivativeKind.THUMBNAIL
            if kind is DerivativeKind.METADATA
            else DerivativeKind.METADATA,
        )

        assert _subjects(db_session) == [subject_key(artifact.id)]

    @pytest.mark.parametrize(
        "kind",
        [DerivativeKind.METADATA, DerivativeKind.THUMBNAIL],
        ids=lambda kind: kind.value,
    )
    def test_rederives_a_3mf_from_the_shared_mesh_recipe(
        self, db_session: Session, make_model, make_file, make_derivative, kind
    ) -> None:
        # Its scene is now read by lib3mf; STL, OBJ and STEP at the shared
        # recipe stay derived (``test_a_fully_derived_artifact_needs_nothing``).
        artifact = make_file(
            make_model(), filename="part.3mf", file_type=FileType.THREE_MF
        )
        shared = {
            DerivativeKind.METADATA: kinds.MESH_GEOMETRY_RECIPE,
            DerivativeKind.THUMBNAIL: kinds.MESH_THUMBNAIL_RECIPE,
        }
        make_derivative(artifact, kind, recipe_version=shared[kind])
        make_derivative(
            artifact,
            DerivativeKind.THUMBNAIL
            if kind is DerivativeKind.METADATA
            else DerivativeKind.METADATA,
        )

        assert _subjects(db_session) == [subject_key(artifact.id)]

    @pytest.mark.parametrize(
        ("file_type", "filename", "job_kind", "old_recipe"),
        [
            pytest.param(
                FileType.STL, "part.stl", JobKind.DERIVATIVES_MESH, 11, id="mesh"
            ),
            pytest.param(
                FileType.GCODE, "part.gcode", JobKind.DERIVATIVES_GCODE, 1, id="gcode"
            ),
        ],
    )
    def test_backfills_previous_thumbnail_recipes(
        self,
        db_session,
        make_model,
        make_file,
        make_derivative,
        file_type,
        filename,
        job_kind,
        old_recipe,
    ):
        artifact = make_file(make_model(), filename=filename, file_type=file_type)
        make_derivative(artifact, DerivativeKind.METADATA)
        make_derivative(artifact, DerivativeKind.THUMBNAIL, recipe_version=old_recipe)

        pending = _subjects(db_session, source=DerivativeSource(group(job_kind)))

        assert pending == [subject_key(artifact.id)]

    def test_one_missing_kind_is_enough(
        self, db_session: Session, mesh, make_derivative
    ) -> None:
        artifact = mesh()
        make_derivative(artifact, DerivativeKind.METADATA)

        assert _subjects(db_session) == [subject_key(artifact.id)]

    def test_a_recipe_bump_makes_every_artifact_pending_again(
        self, db_session: Session, mesh, make_derivative
    ) -> None:
        artifact = mesh()
        make_derivative(artifact, DerivativeKind.METADATA, recipe_version=0)
        make_derivative(artifact, DerivativeKind.THUMBNAIL, recipe_version=0)

        assert _subjects(db_session) == [subject_key(artifact.id)]

    def test_a_regeneration_makes_ready_outputs_pending_again(
        self, db_session: Session, mesh, make_derivative
    ) -> None:
        artifact = mesh()
        earlier = utcnow() - timedelta(hours=1)
        make_derivative(artifact, DerivativeKind.METADATA, updated_at=earlier)
        make_derivative(artifact, DerivativeKind.THUMBNAIL, updated_at=earlier)
        db_session.add(
            DerivativeRegeneration(kind=DerivativeKind.THUMBNAIL, requested_at=utcnow())
        )
        db_session.commit()

        assert _subjects(db_session) == [subject_key(artifact.id)]

    @pytest.mark.parametrize(
        ("fields", "pending"),
        [
            ({"state": DerivativeState.CANCELLED}, False),
            ({"state": DerivativeState.RUNNING}, False),
            ({"state": DerivativeState.FAILED, "exhausted": True}, False),
            ({"state": DerivativeState.SKIPPED}, False),
        ],
        ids=["cancelled", "in-flight", "exhausted", "skipped"],
    )
    def test_satisfied_states_are_not_offered(
        self, db_session: Session, mesh, make_derivative, fields, pending
    ) -> None:
        artifact = mesh()
        make_derivative(artifact, DerivativeKind.METADATA)
        make_derivative(artifact, DerivativeKind.THUMBNAIL, **fields)

        assert bool(_pending(db_session)) is pending

    def test_a_failure_is_offered_again_once_its_backoff_expires(
        self, db_session: Session, mesh, make_derivative
    ) -> None:
        artifact = mesh()
        make_derivative(artifact, DerivativeKind.METADATA)
        make_derivative(
            artifact,
            DerivativeKind.THUMBNAIL,
            state=DerivativeState.FAILED,
            next_attempt_at=utcnow() - timedelta(seconds=1),
        )

        assert _subjects(db_session) == [subject_key(artifact.id)]

    def test_a_failure_waiting_out_its_backoff_is_not_offered(
        self, db_session: Session, mesh, make_derivative
    ) -> None:
        artifact = mesh()
        make_derivative(artifact, DerivativeKind.METADATA)
        make_derivative(
            artifact,
            DerivativeKind.THUMBNAIL,
            state=DerivativeState.FAILED,
            next_attempt_at=utcnow() + timedelta(minutes=5),
        )

        assert _pending(db_session) == []

    def test_work_a_lost_execution_left_in_flight_is_offered_again(
        self, db_session: Session, mesh, make_derivative
    ) -> None:
        artifact = mesh()
        make_derivative(artifact, DerivativeKind.METADATA)
        make_derivative(
            artifact,
            DerivativeKind.THUMBNAIL,
            state=DerivativeState.RUNNING,
            updated_at=utcnow() - timedelta(hours=2),
        )

        assert _subjects(db_session) == [subject_key(artifact.id)]

    def test_a_trashed_artifact_is_not_derived(self, db_session: Session, mesh) -> None:
        mesh(deleted_at=utcnow())

        assert _pending(db_session) == []

    def test_an_external_library_sentinel_is_not_derived(
        self, db_session: Session, mesh
    ) -> None:
        mesh(sha256=SENTINEL_FILE_HASH)

        assert _pending(db_session) == []

    def test_another_groups_artifacts_are_not_offered(
        self, db_session: Session, make_model, make_file
    ) -> None:
        make_file(make_model(), filename="plate.gcode", file_type=FileType.GCODE)

        assert _pending(db_session) == []
        gcode = DerivativeSource(group(JobKind.DERIVATIVES_GCODE))
        assert len(_pending(db_session, source=gcode)) == 1

    def test_never_returns_more_than_asked(self, db_session: Session, mesh) -> None:
        for _ in range(5):
            mesh()

        assert len(_pending(db_session, limit=2)) == 2

    def test_offers_nothing_without_room(self, db_session: Session, mesh) -> None:
        mesh()

        assert _pending(db_session, limit=0) == []


class TestThumbnailWidth:
    def test_a_thumbnail_made_at_another_width_is_not_made_again(
        self, db_session: Session, mesh, make_derivative
    ) -> None:
        # The width is a preference for new thumbnails. Changing it, or its
        # default, must not send the whole library back through the renderer.
        artifact = mesh()
        make_derivative(artifact, DerivativeKind.METADATA)
        make_derivative(
            artifact,
            DerivativeKind.THUMBNAIL,
            output_json='{"width":640,"height":480}',
        )
        _overlay["model_thumbnail_width"] = 320

        assert _pending(db_session) == []


class TestBoundedScan:
    def test_full_id_window_preserves_the_recent_scan_position(
        self, db_session, mesh, monkeypatch
    ):
        monkeypatch.setattr(source_module, "_cover_gpu_ready", lambda: False)
        at = utcnow()
        first = mesh(uploaded_at=at)
        mesh(uploaded_at=at)

        assert _subjects(db_session, limit=1) == [subject_key(first.id)]

        with Session(db_session.get_bind()) as restarted:
            cursor = restarted.get(ReconcileCursor, JobKind.DERIVATIVES_MESH)
            assert cursor.scan_position == first.id
            assert (cursor.scan_recent_at, cursor.scan_recent_file_id) == (None, None)

    def test_scan_parameter_count_is_independent_of_window_population(
        self, db_session, mesh
    ):
        from tests._statements import StatementLog

        def scan():
            with StatementLog().recording() as sql:
                _pending(db_session)
            return sql.max_bound_parameters

        for _ in range(2):
            mesh()
            mesh(uploaded_at=utcnow() - timedelta(days=1))
        scan()  # Settle the durable cursor.
        small = scan()
        for _ in range(12):
            mesh()
            mesh(uploaded_at=utcnow() - timedelta(days=1))

        assert scan() == small

    def test_revisits_old_artifacts_through_the_rotating_window(
        self, db_session: Session, mesh, make_derivative, monkeypatch
    ) -> None:
        # Above the high-water mark a pass sees only new uploads; an old
        # Artifact whose recipe changed is found by the window instead.
        monkeypatch.setattr(source_module, "WINDOW", 2)
        artifacts = [mesh() for _ in range(4)]
        for artifact in artifacts:
            make_derivative(artifact, DerivativeKind.METADATA)
            make_derivative(artifact, DerivativeKind.THUMBNAIL)
        assert _pending(db_session) == []
        db_session.add(
            DerivativeRegeneration(kind=DerivativeKind.THUMBNAIL, requested_at=utcnow())
        )
        db_session.commit()

        found: set[str] = set()
        for _ in range(3):
            found |= set(_subjects(db_session))

        assert found == {subject_key(artifact.id) for artifact in artifacts}

    def test_costs_the_same_however_large_the_library(
        self, db_session: Session, mesh, make_derivative
    ) -> None:
        from app.db.session import get_session_factory

        def statements_for_one_pass() -> int:
            engine = db_session.get_bind()
            seen: list[str] = []

            def count(_conn, _cursor, statement, *_args):
                seen.append(statement)

            event.listen(engine, "before_cursor_execute", count)
            try:
                with get_session_factory().scoped_session() as session:
                    MESH.pending(session, now=utcnow(), limit=10)
            finally:
                event.remove(engine, "before_cursor_execute", count)
            return len(seen)

        def derived_library(size: int) -> None:
            for _ in range(size):
                artifact = mesh()
                make_derivative(artifact, DerivativeKind.METADATA)
                make_derivative(artifact, DerivativeKind.THUMBNAIL)

        # Each size gets a settling pass first: it moves the high-water mark
        # (and the first also creates the cursor), which is one write, not a
        # cost that grows with the library.
        derived_library(3)
        statements_for_one_pass()
        small = statements_for_one_pass()
        derived_library(30)
        statements_for_one_pass()

        # One query per stage, whatever the library holds: nothing per Artifact.
        assert statements_for_one_pass() == small

    def test_reads_the_whole_pass_before_it_writes_the_cursor(
        self, db_session: Session, mesh
    ) -> None:
        # The first write is what takes the database's writer. A cursor flushed
        # while the scan was still reading held it for every query after.
        from app.db.session import get_session_factory

        mesh()
        mesh()
        engine = db_session.get_bind()
        with get_session_factory().scoped_session() as session:
            MESH.pending(session, now=utcnow(), limit=10)
        seen: list[str] = []

        def record(_conn, _cursor, statement, *_args):
            seen.append(statement.split()[0].upper())

        event.listen(engine, "before_cursor_execute", record)
        try:
            with get_session_factory().scoped_session() as session:
                MESH.pending(session, now=utcnow(), limit=1)
        finally:
            event.remove(engine, "before_cursor_execute", record)

        assert (seen.count("UPDATE"), seen[-1]) == (1, "UPDATE")


class TestNextDue:
    def test_is_the_earliest_failure_backoff_that_expires(
        self, db_session: Session, mesh, make_derivative
    ) -> None:
        now = utcnow()
        soon = now + timedelta(minutes=2)
        make_derivative(
            mesh(),
            DerivativeKind.THUMBNAIL,
            state=DerivativeState.FAILED,
            next_attempt_at=soon,
        )
        make_derivative(
            mesh(),
            DerivativeKind.METADATA,
            state=DerivativeState.FAILED,
            next_attempt_at=now + timedelta(hours=1),
        )

        due = MESH.next_due(db_session, now=now)

        assert due is not None
        assert abs((due - soon).total_seconds()) < 1

    def test_nothing_backing_off_has_no_due_time(self, db_session: Session) -> None:
        assert MESH.next_due(db_session, now=utcnow()) is None


class TestSubjects:
    def test_round_trips_an_artifact_id(self) -> None:
        assert file_id_of(subject_key(42)) == 42

    @pytest.mark.parametrize("subject", ["model/42", "file/", "file/x", "42"])
    def test_refuses_what_is_not_a_derivative_subject(self, subject: str) -> None:
        with pytest.raises(ValueError, match="not_a_derivative_subject"):
            file_id_of(subject)


class TestMeshContinuationSource:
    @staticmethod
    def _ready(artifact, make_derivative):
        make_derivative(artifact, DerivativeKind.METADATA)
        make_derivative(artifact, DerivativeKind.THUMBNAIL)

    def test_discovers_pending_analysis_after_basics_ready(
        self, db_session, mesh, make_derivative, make_mesh_continuation
    ):
        artifact = mesh()
        self._ready(artifact, make_derivative)
        make_mesh_continuation(artifact)
        assert _subjects(db_session) == [subject_key(artifact.id)]

    def test_waits_until_continuation_due(
        self, db_session, mesh, make_derivative, make_mesh_continuation
    ):
        artifact = mesh()
        self._ready(artifact, make_derivative)
        due = utcnow() + timedelta(minutes=3)
        make_mesh_continuation(artifact, available_at=due)
        now = utcnow()
        assert MESH.pending(db_session, now=now, limit=10) == []
        assert MESH.next_due(db_session, now=now) == due
        assert [
            item.subject_key for item in MESH.pending(db_session, now=due, limit=10)
        ] == [subject_key(artifact.id)]

    def test_discovers_obsolete_input_for_retirement(
        self, db_session, mesh, make_derivative, make_mesh_continuation
    ):
        artifact = mesh()
        self._ready(artifact, make_derivative)
        make_mesh_continuation(
            artifact, source_sha256="b" * 64, algorithm_version="historical-recipe"
        )
        assert _subjects(db_session) == [subject_key(artifact.id)]

    @pytest.mark.parametrize("hidden", ["trash", "wrong-type"])
    def test_ignores_inapplicable_continuation(
        self, db_session, mesh, make_derivative, make_mesh_continuation, hidden
    ):
        artifact = mesh()
        self._ready(artifact, make_derivative)
        make_mesh_continuation(artifact, available_at=utcnow() + timedelta(minutes=1))
        if hidden == "trash":
            artifact.deleted_at = utcnow()
        else:
            artifact.file_type = FileType.GCODE
        db_session.add(artifact)
        db_session.commit()
        assert _subjects(db_session) == []
        assert MESH.next_due(db_session, now=utcnow()) is None

    def test_bounds_continuation_discovery(
        self, db_session, mesh, make_derivative, make_mesh_continuation
    ):
        artifacts = [mesh() for _ in range(5)]
        for artifact in artifacts:
            self._ready(artifact, make_derivative)
            make_mesh_continuation(artifact)
        subjects = _subjects(db_session, limit=2)
        assert subjects == [subject_key(artifact.id) for artifact in artifacts[:2]]

    def test_job_retention_preserves_pending_analysis(
        self, db_session, mesh, make_derivative, make_mesh_continuation, make_job
    ):
        from app.db.models import JobState, MeshFingerprintContinuation

        artifact = mesh()
        self._ready(artifact, make_derivative)
        job = make_job(
            kind=JobKind.DERIVATIVES_MESH,
            state=JobState.COMPLETED,
            attempts=1,
            subject=subject_key(artifact.id),
        )
        pending = make_mesh_continuation(artifact, job=job)
        historical_id = job.id
        db_session.delete(job)
        db_session.commit()
        db_session.expire_all()
        current = db_session.get(MeshFingerprintContinuation, artifact.id)
        assert current is not None and current.token == pending.token
        assert current.job_id == historical_id
        assert _subjects(db_session) == [subject_key(artifact.id)]


class TestPriorityDiscovery:
    @staticmethod
    def pending(session, *, total=1, interactive=1, backfill=1):
        from app.modules.work.contracts import DiscoveryBudget

        # Reconstructing the source must preserve the durable scan and turn.
        source = DerivativeSource(group(JobKind.DERIVATIVES_MESH))
        return source.pending_prioritized(
            session,
            now=utcnow(),
            budget=DiscoveryBudget(
                total=total, interactive=interactive, backfill=backfill
            ),
        )

    def test_recent_cursor_stops_before_the_first_unreturned_tie(
        self, db_session, mesh, make_derivative
    ):
        at = utcnow()
        first, ready, last = (mesh(uploaded_at=at) for _ in range(3))
        make_derivative(ready, DerivativeKind.METADATA)
        make_derivative(ready, DerivativeKind.THUMBNAIL)

        (chosen,) = self.pending(db_session, backfill=0)

        assert chosen.subject_key == subject_key(first.id)
        with Session(db_session.get_bind()) as restarted:
            cursor = restarted.get(ReconcileCursor, JobKind.DERIVATIVES_MESH)
            assert cursor.scan_recent_file_id == ready.id
            (following,) = self.pending(restarted, backfill=0)
            assert following.subject_key == subject_key(last.id)

    def test_exhausted_recent_cursor_still_checks_the_newest_window(
        self, db_session, mesh, monkeypatch
    ):
        monkeypatch.setattr(source_module, "WINDOW", 2)
        for _ in range(3):
            mesh()
        last = mesh()
        cursor = ReconcileCursor(
            source=JobKind.DERIVATIVES_MESH,
            scan_recent_at=last.uploaded_at,
            scan_recent_file_id=last.id,
        )
        db_session.add(cursor)
        db_session.commit()

        (chosen,) = self.pending(db_session, backfill=0)

        assert chosen.subject_key == subject_key(last.id)
        assert (cursor.scan_recent_at, cursor.scan_recent_file_id) == (None, None)

    def test_recent_upload_bypasses_an_old_unscanned_prefix(
        self, db_session, mesh, monkeypatch
    ):
        monkeypatch.setattr(source_module, "WINDOW", 2)
        for _ in range(5):
            mesh(uploaded_at=utcnow() - timedelta(days=30))
        recent = mesh()
        (item,) = self.pending(db_session, backfill=0)
        assert item.subject_key == subject_key(recent.id)
        assert item.priority is WorkPriority.INTERACTIVE

    def test_recent_upload_below_the_scan_cursor_remains_interactive(
        self, db_session, mesh
    ):
        from app.db.models import ReconcileCursor

        recent = mesh()
        db_session.add(
            ReconcileCursor(
                source=JobKind.DERIVATIVES_MESH,
                scan_high_water=recent.id,
                scan_position=recent.id,
            )
        )
        db_session.commit()
        (item,) = self.pending(db_session, backfill=0)
        assert item.subject_key == subject_key(recent.id)
        assert item.priority is WorkPriority.INTERACTIVE

    @pytest.mark.parametrize("state", ["QUEUED", "RUNNING", "INTERRUPTED"])
    def test_active_subjects_cannot_consume_the_result_limit(
        self, db_session, mesh, make_job, monkeypatch, state
    ):
        from app.db.models import JobState

        monkeypatch.setattr(source_module, "WINDOW", 2)
        pending = mesh()
        active = mesh()
        make_job(
            kind=JobKind.DERIVATIVES_MESH,
            subject=subject_key(active.id),
            state=JobState[state],
        )
        (item,) = self.pending(db_session, backfill=0)
        assert item.subject_key == subject_key(pending.id)

    def test_recent_pagination_passes_a_ready_candidate_prefix(
        self, db_session, mesh, make_derivative, monkeypatch
    ):
        monkeypatch.setattr(source_module, "WINDOW", 2)
        pending = mesh()
        for _ in range(5):
            ready = mesh()
            make_derivative(ready, DerivativeKind.METADATA)
            make_derivative(ready, DerivativeKind.THUMBNAIL)
        found = []
        for _ in range(4):
            items = self.pending(db_session, backfill=0)
            assert len(items) <= 1
            found.extend(items)
        assert subject_key(pending.id) in {item.subject_key for item in found}
        assert all(item.priority is WorkPriority.INTERACTIVE for item in found)

    def test_one_item_budget_gives_backfill_a_durable_turn(
        self, db_session, mesh, make_derivative
    ):
        old = mesh(uploaded_at=utcnow() - timedelta(days=30))
        priorities = []
        subjects = []
        for _ in range(2):
            mesh()
            (item,) = self.pending(db_session)
            priorities.append(item.priority)
            subjects.append(item.subject_key)
            artifact_id = file_id_of(item.subject_key)
            from app.db.models import File

            artifact = db_session.get(File, artifact_id)
            make_derivative(artifact, DerivativeKind.METADATA)
            make_derivative(artifact, DerivativeKind.THUMBNAIL)
        assert set(priorities) == {WorkPriority.INTERACTIVE, WorkPriority.BACKFILL}
        assert subject_key(old.id) in subjects

    def test_new_uploads_cannot_extend_an_old_rotation_forever(
        self, db_session, mesh, make_derivative, monkeypatch
    ):
        monkeypatch.setattr(source_module, "WINDOW", 2)
        old = [mesh(uploaded_at=utcnow() - timedelta(days=30)) for _ in range(5)]
        discovered = set()
        for _ in range(12):
            for _ in range(3):
                mesh()
            items = self.pending(db_session, interactive=0)
            assert len(items) <= 1
            for item in items:
                assert item.priority is WorkPriority.BACKFILL
                discovered.add(item.subject_key)
                artifact = next(
                    row for row in old if subject_key(row.id) == item.subject_key
                )
                make_derivative(artifact, DerivativeKind.METADATA)
                make_derivative(artifact, DerivativeKind.THUMBNAIL)
        assert discovered == {subject_key(item.id) for item in old}

    def test_full_backfill_quota_preserves_the_old_scan_round(
        self, db_session, mesh, monkeypatch
    ):
        from app.db.models import ReconcileCursor

        monkeypatch.setattr(source_module, "WINDOW", 2)
        old = [mesh(uploaded_at=utcnow() - timedelta(days=30)) for _ in range(3)]
        frozen_upper = old[-1].id
        db_session.add(
            ReconcileCursor(
                source=JobKind.DERIVATIVES_MESH,
                scan_high_water=frozen_upper,
                scan_position=0,
            )
        )
        db_session.commit()
        for _ in range(3):
            mesh()
            items = self.pending(db_session, backfill=0)
            assert len(items) == 1
            assert items[0].priority is WorkPriority.INTERACTIVE
            cursor = db_session.get(ReconcileCursor, JobKind.DERIVATIVES_MESH)
            assert cursor is not None
            assert cursor.scan_position == 0
            assert cursor.scan_high_water == frozen_upper
        (item,) = self.pending(db_session, interactive=0)
        assert item.subject_key == subject_key(old[0].id)
        assert item.priority is WorkPriority.BACKFILL
        cursor = db_session.get(ReconcileCursor, JobKind.DERIVATIVES_MESH)
        assert cursor is not None
        assert cursor.scan_high_water == frozen_upper


class TestMeshDiscoveryOrder:
    @pytest.mark.parametrize("backfill", [0, 1])
    def test_serves_recent_covers_from_a_fixed_upload_window(
        self, db_session, mesh, monkeypatch, backfill
    ):
        monkeypatch.setattr(source_module, "_cover_gpu_ready", lambda: False)
        at = utcnow()
        files = [mesh(uploaded_at=at) for _ in range(18)]

        items = TestPriorityDiscovery.pending(
            db_session, total=4, interactive=4, backfill=backfill
        )

        assert [item.subject_key for item in items] == [
            subject_key(files[i].id) for i in (0, 17, 1, 16)
        ]

    def test_keeps_scanning_after_the_first_row_is_claimed(
        self, db_session, mesh, make_job, monkeypatch
    ):
        monkeypatch.setattr(source_module, "_cover_gpu_ready", lambda: False)
        files = [mesh() for _ in range(20)]
        for file in files[-6:]:
            make_job(kind=JobKind.DERIVATIVES_MESH, subject=subject_key(file.id))

        assert _subjects(db_session, limit=4) == [
            subject_key(file.id) for file in files[:4]
        ]

    @pytest.mark.parametrize("backfill", [0, 1])
    def test_resumes_at_the_displaced_cover(
        self, db_session, mesh, make_job, monkeypatch, backfill
    ):
        monkeypatch.setattr(source_module, "_cover_gpu_ready", lambda: False)
        at = utcnow()
        files = [mesh(uploaded_at=at) for _ in range(18)]
        first = TestPriorityDiscovery.pending(
            db_session, total=4, interactive=4, backfill=backfill
        )
        for item in first:
            make_job(kind=JobKind.DERIVATIVES_MESH, subject=item.subject_key)
        expected = [subject_key(files[i].id) for i in (2, 15, 3, 14)]

        with Session(db_session.get_bind()) as restarted:
            following = TestPriorityDiscovery.pending(
                restarted, total=4, interactive=4, backfill=backfill
            )
            assert [item.subject_key for item in following] == expected

    def test_retains_backfill_priority_during_a_burst(
        self, db_session, mesh, monkeypatch
    ):
        monkeypatch.setattr(source_module, "_cover_gpu_ready", lambda: False)
        old = mesh(uploaded_at=utcnow() - timedelta(days=1))
        files = [mesh() for _ in range(16)]
        db_session.add(
            ReconcileCursor(
                source=JobKind.DERIVATIVES_MESH,
                discovery_next_priority=WorkPriority.BACKFILL,
            )
        )
        db_session.commit()

        items = TestPriorityDiscovery.pending(
            db_session, total=3, interactive=3, backfill=1
        )
        assert [item.subject_key for item in items] == [
            subject_key(row.id) for row in (old, files[0], files[-1])
        ]

    def test_gpu_compares_sizes_across_both_recent_windows(
        self, db_session, mesh, monkeypatch
    ):
        monkeypatch.setattr(source_module, "WINDOW", 2)
        monkeypatch.setattr(source_module.client, "render_ready", lambda **kwargs: True)
        for size in (600, 700, 10, 500):
            mesh(size_bytes=size)
        smallest_in_windows = mesh(size_bytes=100)

        (chosen,) = TestPriorityDiscovery.pending(db_session, backfill=0)

        assert chosen.subject_key == subject_key(smallest_in_windows.id)

    def test_cpu_keeps_discovery_order_without_accelerating_large_covers(
        self, db_session, mesh, monkeypatch
    ):
        monkeypatch.setitem(_overlay, "compute_render_policy", "qualified")
        medium, small, _large = (
            mesh(size_bytes=size) for size in (200, 100, 50_000_000)
        )

        assert _subjects(db_session, limit=2) == [
            subject_key(medium.id),
            subject_key(small.id),
        ]

    def test_keeps_scan_order_when_the_broker_probe_times_out(
        self, db_session, mesh, monkeypatch
    ):
        def timed_out(**kwargs):
            raise TimeoutError("compute_deadline")

        monkeypatch.setattr(source_module.client, "render_ready", timed_out)
        old, new = (mesh(size_bytes=size) for size in (800, 100))

        assert _subjects(db_session) == [subject_key(old.id), subject_key(new.id)]

    def test_accelerates_at_most_one_large_cover_per_batch(
        self, db_session, mesh, monkeypatch
    ):
        monkeypatch.setattr(source_module.client, "render_ready", lambda **kwargs: True)
        artifacts = [mesh(size_bytes=size) for size in (500, 900, 50, 100, 300, 800)]

        assert _subjects(db_session, limit=5) == [
            subject_key(artifacts[index].id) for index in (2, 1, 0, 3, 4)
        ]

    def test_resolves_equal_sizes_by_artifact_id(self, db_session, mesh, monkeypatch):
        monkeypatch.setattr(source_module.client, "render_ready", lambda **kwargs: True)
        large, later_large, small, later_small = (
            mesh(size_bytes=size) for size in (800, 800, 50, 50)
        )

        assert _subjects(db_session, limit=2) == [
            subject_key(small.id),
            subject_key(large.id),
        ]
        assert later_large.id != large.id
        assert later_small.id != small.id

    def test_resumes_gpu_rotation_after_a_new_session(
        self, db_session, mesh, make_job, monkeypatch
    ):
        monkeypatch.setattr(source_module.client, "render_ready", lambda **kwargs: True)
        _medium, small, large = (mesh(size_bytes=size) for size in (200, 100, 800))
        assert _subjects(db_session, limit=1) == [subject_key(small.id)]
        make_job(kind=JobKind.DERIVATIVES_MESH, subject=subject_key(small.id))
        expected = subject_key(large.id)

        with Session(db_session.get_bind()) as restarted:
            assert _subjects(restarted, limit=1) == [expected]

    def test_services_backfill_during_accelerated_arrivals(
        self, db_session, mesh, make_job, monkeypatch
    ):
        monkeypatch.setattr(source_module.client, "render_ready", lambda **kwargs: True)
        old = [mesh(uploaded_at=utcnow() - timedelta(days=30)) for _ in range(3)]
        discovered = []
        for _ in range(2 * len(old)):
            mesh(size_bytes=1_000_000)
            mesh(size_bytes=100)
            (item,) = _pending(db_session, limit=1)
            make_job(kind=JobKind.DERIVATIVES_MESH, subject=item.subject_key)
            if item.priority is WorkPriority.BACKFILL:
                discovered.append(item.subject_key)
        assert discovered == [subject_key(row.id) for row in old]
