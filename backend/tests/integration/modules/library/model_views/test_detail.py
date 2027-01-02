"""Editable provenance receipts preserve identity without a per-source read loop."""

from datetime import datetime, timezone

import pytest
from sqlalchemy import event
from sqlmodel import Session

from app.core.errors import OperationError
from app.core.time import utcnow
from app.db.models import DerivativeKind, LibrarySourceKind, PrintJob, PrintJobState
from app.db.stored_ids import stored_id
from app.modules.administration.runtime_config import set_external_libraries_enabled
from app.modules.derivatives.records import model_revision
from app.modules.library import provenance
from app.modules.library.model_views import detail as detail_views
from app.modules.library.model_views.detail import (
    artifact_outcomes,
    detail,
    provenance_detail,
)
from tests._statements import StatementLog
from tests.factories import (
    build_derivative,
    build_external_library,
    build_file,
    build_model,
)
from tests.factories.provenance import build_cover, build_provenance_source


class TestProvenanceDetail:
    def test_refuses_absent_model(self, db_session: Session):
        with pytest.raises(OperationError, match="model_not_found"):
            provenance_detail(db_session, 999999)

    @pytest.mark.usefixtures("no_planner_statistics")
    def test_scopes_cover_metadata_to_model(
        self, db_session, make_model, make_provenance_source, make_cover, make_capture
    ):
        model = make_model()
        source = make_provenance_source(model)
        cover = make_cover(source)
        other_source = make_provenance_source(make_model())
        other_cover = make_cover(other_source)
        make_capture(other_source)
        second = make_provenance_source(model, source_item_id="789")
        latest = datetime(2026, 1, 2, tzinfo=timezone.utc)
        first = make_capture(source, captured_at=latest)
        second_at_latest = make_capture(source, captured_at=latest)
        early = make_capture(
            source, captured_at=datetime(2026, 1, 1, tzinfo=timezone.utc)
        )
        db_session.connection().exec_driver_sql("ANALYZE provenance_captures")

        result = provenance_detail(db_session, model.id)

        assert (result.edit_version, result.edit_epoch) == (
            model.edit_version,
            model.edit_epoch,
        )
        assert [
            (entry.id, [capture.id for capture in entry.captures])
            for entry in result.sources
        ] == [
            (source.id, [second_at_latest.id, first.id, early.id]),
            (second.id, []),
        ]
        assert result.sources[1].cover is None
        assert result.sources[0].cover is not None
        assert result.sources[0].cover.id == cover.id
        assert result.sources[0].cover.id != other_cover.id

    def test_preserves_override_origins(
        self, db_session, make_model, make_provenance_source
    ):
        model = make_model()
        source = make_provenance_source(model)
        for name, value in [("title", "Gear"), ("creator_name", "Sam")]:
            provenance.set_user_override(
                db_session, provenance_source_id=source.id, field_name=name, value=value
            )
        db_session.flush()

        result = provenance_detail(db_session, model.id)

        assert [
            (
                field.field_name,
                field.captured_origin,
                field.effective_origin,
                field.effective_value,
            )
            for field in result.sources[0].fields
        ] == [
            ("creator_name", "inferred", "user", "Sam"),
            ("title", "inferred", "user", "Gear"),
        ]

    def test_keeps_query_count_fixed(
        self, db_session: Session, sql_statements: StatementLog
    ):
        model = build_model(db_session)
        model_id = stored_id(model)
        build_cover(db_session, build_provenance_source(db_session, model))
        with sql_statements.recording():
            first = provenance_detail(db_session, model_id)
        initial_count = sql_statements.count
        assert len(first.sources) == 1
        for _ in range(9):
            build_cover(db_session, build_provenance_source(db_session, model))

        with sql_statements.recording():
            expanded = provenance_detail(db_session, model_id)

        assert len(expanded.sources) == 10
        assert all(source.cover is not None for source in expanded.sources)
        assert sql_statements.count == initial_count


class TestDerivativesRevision:
    def test_predates_a_preview_that_finishes_during_the_read(
        self, db_session: Session, make_user, make_model, make_file, monkeypatch
    ):
        model = make_model()
        artifact = make_file(model, filename="part.stl")
        read_previews = detail_views.preview_summaries

        def finish_a_preview_after(session, models):
            previews = read_previews(session, models)
            build_derivative(session, artifact, DerivativeKind.THUMBNAIL)
            return previews

        monkeypatch.setattr(detail_views, "preview_summaries", finish_a_preview_after)

        read = detail(db_session, model.id, make_user(superuser=True))

        assert read is not None
        assert read.derivatives_revision != model_revision(db_session, model.id)


class TestArtifactOutcomes:
    def test_compares_measurements_without_loading_job_entities(
        self, db_session, make_model, make_file, make_print_job
    ):
        model = make_model()
        file = make_file(model)
        empty = make_file(model)
        for state, seconds, grams, cost in (
            (PrintJobState.COMPLETED, 11, 3.5, 0.1),
            (PrintJobState.FAILED, None, 2.0, 0.2),
            (PrintJobState.CANCELLED, 0, None, 0.3),
        ):
            make_print_job(
                file,
                state=state,
                started_at=utcnow(),
                actual_duration_s=seconds,
                filament_g_effective=grams,
                cost=cost,
            )
        model_id, file_id, empty_id = model.id, file.id, empty.id
        db_session.expunge_all()
        loaded = []

        @event.listens_for(db_session, "loaded_as_persistent")
        def record_job(_session, row):
            if isinstance(row, PrintJob):
                loaded.append(row.id)

        rows = artifact_outcomes(db_session, model_id, [empty_id, file_id])

        assert rows[0]["print_count"] == 0
        assert rows[0]["total_cost"] is None
        assert rows[1] == {
            "file_id": file_id,
            "print_count": 3,
            "completed_count": 1,
            "failed_count": 1,
            "cancelled_count": 1,
            "success_rate": 0.5,
            "average_duration_s": 5.5,
            "total_filament_g": 5.5,
            "total_cost": 0.6,
        }
        assert loaded == []

    def test_counts_a_print_marked_bad_as_failed(
        self, db_session, make_model, make_file, make_print_job, make_print_review
    ):
        file = make_file(make_model())
        printed = {"state": PrintJobState.COMPLETED, "started_at": utcnow()}
        make_print_job(file, **printed)
        make_print_review(make_print_job(file, **printed))

        [row] = artifact_outcomes(db_session, file.model_id, [file.id])

        assert (row["completed_count"], row["failed_count"]) == (1, 1)
        assert row["success_rate"] == 0.5

    def test_leaves_an_unexplained_end_out_of_the_success_rate(
        self, db_session, make_model, make_file, make_print_job
    ):
        file = make_file(make_model())
        make_print_job(file, state=PrintJobState.COMPLETED, started_at=utcnow())
        make_print_job(
            file,
            state=PrintJobState.FAILED,
            started_at=utcnow(),
            error="print_end_unexplained",
        )

        [row] = artifact_outcomes(db_session, file.model_id, [file.id])

        assert (row["print_count"], row["failed_count"]) == (2, 0)
        assert row["success_rate"] == 1

    @pytest.mark.parametrize(
        ("job", "prints"),
        [
            pytest.param({}, 0, id="only-uploaded"),
            pytest.param({"started_at": utcnow()}, 1, id="printed"),
            pytest.param({"start_requested_at": utcnow()}, 1, id="told-by-hand"),
            pytest.param({"source": "manual"}, 1, id="recorded-by-hand"),
        ],
    )
    def test_counts_no_print_for_a_file_that_was_only_sent(
        self, db_session, make_model, make_file, make_print_job, job, prints
    ):
        file = make_file(make_model())
        sent = {"state": PrintJobState.COMPLETED, "start_requested_at": None}
        make_print_job(file, **(sent | job))

        [row] = artifact_outcomes(db_session, file.model_id, [file.id])

        assert (row["print_count"], row["completed_count"]) == (prints, prints)

    def test_rejects_mixed_model_outcomes(self, db_session, make_model, make_file):
        model = make_model()
        first = make_file(model)
        second = make_file(model)
        foreign = make_file(make_model())

        ids = [second.id, first.id, second.id]
        rows = artifact_outcomes(db_session, model.id, ids)

        assert [row["file_id"] for row in rows] == [second.id, first.id]
        assert artifact_outcomes(db_session, model.id, [*ids, foreign.id]) == []


class TestFileHashes:
    def test_returns_file_sha_without_geometry(
        self, db_session, make_user, make_model, make_file
    ):
        model = make_model()
        file = make_file(model)
        result = detail(db_session, model.id, make_user(superuser=True))
        assert result is not None
        assert [(row.sha256, row.geometric_sha256) for row in result.files] == [
            (file.sha256, None)
        ]

    def test_returns_current_whole_mesh_sha(
        self, db_session, make_user, make_model, make_file, make_geometry_fingerprint
    ):
        model = make_model()
        file = make_file(model)
        make_geometry_fingerprint(
            file, state="ready", physical_hash_0="a" * 64, normalized_hash_0="b" * 64
        )
        result = detail(db_session, model.id, make_user(superuser=True))
        assert result is not None
        assert result.files[0].geometric_sha256 == "a" * 64

    @pytest.mark.parametrize("state", ["pending", "partial", "unsupported", "failed"])
    def test_omits_unfinished_geometry(
        self,
        db_session,
        make_user,
        make_model,
        make_file,
        make_geometry_fingerprint,
        state,
    ):
        model = make_model()
        file = make_file(model)
        make_geometry_fingerprint(file, state=state, physical_hash_0="a" * 64)
        result = detail(db_session, model.id, make_user(superuser=True))
        assert result is not None
        assert result.files[0].geometric_sha256 is None

    @pytest.mark.parametrize(
        "overrides",
        [
            {"source_sha256": "f" * 64},
            {"algorithm_version": "geometry-obsolete"},
            {"component_index": 1},
            {"physical_hash_0": None},
        ],
        ids=["changed-source", "old-recipe", "component-only", "missing-digest"],
    )
    def test_omits_inapplicable_geometry(
        self,
        db_session,
        make_user,
        make_model,
        make_file,
        make_geometry_fingerprint,
        overrides,
    ):
        model = make_model()
        file = make_file(model)
        make_geometry_fingerprint(
            file, **({"state": "ready", "physical_hash_0": "a" * 64} | overrides)
        )
        result = detail(db_session, model.id, make_user(superuser=True))
        assert result is not None
        assert result.files[0].geometric_sha256 is None

    def test_keeps_hashes_scoped_to_live_model_files(
        self, db_session, make_user, make_model, make_file, make_geometry_fingerprint
    ):
        model = make_model()
        file = make_file(model)
        make_geometry_fingerprint(file, state="ready", physical_hash_0="a" * 64)
        for other in [make_file(model, trashed=True), make_file(make_model())]:
            make_geometry_fingerprint(other, state="ready", physical_hash_0="b" * 64)
        result = detail(db_session, model.id, make_user(superuser=True))
        assert result is not None
        assert [(row.id, row.geometric_sha256) for row in result.files] == [
            (file.id, "a" * 64)
        ]

    def test_keeps_geometry_read_count_fixed(
        self,
        db_session,
        sql_statements,
        make_user,
        make_model,
        make_file,
        make_geometry_fingerprint,
    ):
        model = make_model()
        model_id = model.id
        user = make_user(superuser=True)
        make_geometry_fingerprint(
            make_file(model), state="ready", physical_hash_0="a" * 64
        )
        # Warm relationship loading equally before each measurement.
        detail(db_session, model_id, user)
        with sql_statements.recording():
            first = detail(db_session, model_id, user)
        initial_count = sql_statements.count
        assert first is not None and len(first.files) == 1
        for _ in range(9):
            make_geometry_fingerprint(
                make_file(model), state="ready", physical_hash_0="b" * 64
            )
        detail(db_session, model_id, user)
        with sql_statements.recording():
            expanded = detail(db_session, model_id, user)
        assert expanded is not None and len(expanded.files) == 10
        assert sql_statements.count == initial_count

    def test_refuses_hashes_without_collection_access(
        self, db_session, make_user, make_model, make_file, make_collection
    ):
        model = make_model(collection=make_collection())
        make_file(model)
        assert detail(db_session, model.id, make_user()) is None


class TestLibrarySource:
    """Where a new revision of a Model goes, so the upload dialog can say it."""

    @pytest.fixture
    def admin(self, make_user):
        return make_user(superuser=True)

    def _indexed_model(self, session: Session, library):
        model = build_model(session)
        build_file(
            session,
            model,
            filename="part.stl",
            external=True,
            external_library_id=library.id,
        )
        return model

    def test_a_vault_model_has_no_library_source(self, db_session: Session, admin):
        set_external_libraries_enabled(db_session, True)
        model = build_model(db_session)
        build_file(db_session, model, filename="part.stl")

        result = detail(db_session, stored_id(model), admin)

        assert result is not None
        assert result.library_source is None

    def test_a_read_only_source_is_named(self, db_session: Session, admin, tmp_path):
        set_external_libraries_enabled(db_session, True)
        (tmp_path / "share").mkdir()
        library = build_external_library(db_session, tmp_path / "share", name="NAS")
        model = self._indexed_model(db_session, library)

        result = detail(db_session, model.id, admin)

        assert result is not None
        assert result.library_source is not None
        assert (
            result.library_source.name,
            result.library_source.writeback_enabled,
        ) == (
            "NAS",
            False,
        )

    def test_a_write_back_source_is_reported(
        self, db_session: Session, admin, tmp_path
    ):
        set_external_libraries_enabled(db_session, True)
        (tmp_path / "share").mkdir()
        library = build_external_library(
            db_session, tmp_path / "share", writeback_enabled=True
        )
        model = self._indexed_model(db_session, library)

        result = detail(db_session, model.id, admin)

        assert result is not None
        assert result.library_source is not None
        assert result.library_source.writeback_enabled is True

    def test_a_remote_source_is_read_only(self, db_session: Session, admin):
        set_external_libraries_enabled(db_session, True)
        library = build_external_library(
            db_session, "source://1", source_kind=LibrarySourceKind.S3
        )
        model = self._indexed_model(db_session, library)

        result = detail(db_session, model.id, admin)

        assert result is not None
        assert result.library_source is not None
        assert result.library_source.writeback_enabled is False

    def test_disabled_sources_report_none(self, db_session: Session, admin, tmp_path):
        # With Library sources off every new file goes to the vault anyway.
        (tmp_path / "share").mkdir()
        library = build_external_library(db_session, tmp_path / "share")
        model = self._indexed_model(db_session, library)
        set_external_libraries_enabled(db_session, False)

        result = detail(db_session, model.id, admin)

        assert result is not None
        assert result.library_source is None
