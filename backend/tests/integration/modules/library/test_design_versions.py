"""Design Versions: where an Artifact lands, and which version the library shows.

A Model keeps its identity while its design changes. These tests hold the
rules every writer shares: a version exists only with its primary geometry,
numbers never repeat, ancestry only points backwards inside one Model, a
digest belongs to one Model, and nothing but an explicit activation changes
the active version.
"""

from __future__ import annotations

import hashlib
import json
import threading
from pathlib import Path

import pytest
from sqlalchemy import event, text
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, SQLModel, create_engine, select

from app.core.config import _overlay
from app.core.errors import OperationError
from app.db.models import (
    DesignSourceHash,
    DesignVersion,
    DesignVersionParent,
    File,
    FileType,
    Model,
    PrintJobState,
)
from app.db.session import SQLiteSessionFactory, _set_sqlite_pragmas
from app.modules.ingestion import ingestion
from app.modules.library import design_versions
from app.modules.library.design_versions import (
    ExistingDesign,
    NewDesign,
    SourceDesign,
)
from app.modules.library.model_views import design_history
from app.modules.storage.storage_backend.runtime import get_backend
from tests.factories import (
    build_design_version,
    build_file,
    build_model,
    build_print_job,
    build_printer,
    build_share_link,
    build_user,
    content,
)
from tests.fakes.sqlite_work import query_plans, sqlite_work


@pytest.fixture
def storage(tmp_path: Path):
    _overlay["storage_backend"] = "local"
    _overlay["data_dir"] = tmp_path / "files"
    _overlay["thumb_dir"] = tmp_path / "thumbs"
    for role, root in (("data", tmp_path / "files"), ("thumb", tmp_path / "thumbs")):
        root.mkdir()
        (root / ".printstash-storage-root.json").write_text(
            json.dumps({"format": 1, "installation": "a" * 64, "role": role}),
            encoding="utf-8",
        )
    yield get_backend()
    for key in ("storage_backend", "data_dir", "thumb_dir"):
        _overlay.pop(key, None)


def _staged(tmp_path: Path, name: str, data: bytes) -> tuple[Path, str]:
    path = tmp_path / name
    path.write_bytes(data)
    return path, hashlib.sha256(data).hexdigest()


def _persist(
    session: Session,
    model: Model,
    tmp_path: Path,
    name: str,
    data: bytes,
    design,
    *,
    file_type: FileType | None = None,
    ingestion_key: str | None = None,
) -> File:
    path, digest = _staged(tmp_path, name, data)
    return ingestion.persist_artifact(
        session,
        ingestion.ArtifactCommand(
            model=model,
            staged_path=path,
            original_filename=name,
            file_type=file_type or FileType(name.rsplit(".", 1)[-1]),
            blob_hash=digest,
            design=design(digest) if callable(design) else design,
            ingestion_key=ingestion_key,
        ),
    )


def _new(parents: tuple[int, ...], label: str | None = None):
    return lambda digest: NewDesign(
        parent_ids=parents, source_sha256=digest, label=label
    )


@pytest.fixture
def first(db_session: Session, storage, tmp_path: Path) -> tuple[Model, File]:
    """A Model created the way ingestion creates one, with its first STL."""
    data = content.binary_stl(triangles=2)
    model, _ = ingestion.resolve_or_create_model(
        db_session, dedup_hash=hashlib.sha256(data).hexdigest(), model_name="Bracket"
    )
    row = _persist(
        db_session, model, tmp_path, "bracket.stl", data, SourceDesign(model.hash)
    )
    db_session.refresh(model)
    return model, row


def _versions(session: Session, model: Model) -> list[DesignVersion]:
    return list(
        session.exec(
            select(DesignVersion)
            .where(DesignVersion.model_id == model.id)
            .order_by(DesignVersion.number)
        ).all()
    )


def _parents(session: Session, version: DesignVersion) -> list[int]:
    return list(
        session.exec(
            select(DesignVersionParent.parent_version_id)
            .where(DesignVersionParent.version_id == version.id)
            .order_by(DesignVersionParent.position)
        ).all()
    )


class TestFirstVersion:
    def test_first_artifact_creates_an_active_v1_that_owns_the_creation_key(
        self, db_session: Session, first
    ) -> None:
        model, row = first

        [v1] = _versions(db_session, model)
        assert (v1.number, model.active_design_version_id) == (1, v1.id)
        assert row.design_version_id == v1.id
        identity = db_session.get(DesignSourceHash, model.hash)
        assert identity is not None and identity.design_version_id == v1.id

    def test_a_reimport_of_known_bytes_joins_the_version_that_owns_them(
        self, db_session: Session, first, tmp_path: Path, storage
    ) -> None:
        model, _ = first
        v2 = _persist(
            db_session,
            model,
            tmp_path,
            "bracket-v2.stl",
            content.binary_stl(triangles=3),
            _new((model.active_design_version_id,)),
        )
        again, created = ingestion.resolve_or_create_model(
            db_session, dedup_hash=v2.sha256, model_name="Elsewhere"
        )
        assert (again.id, created) == (model.id, False)

        gcode = _persist(
            db_session,
            again,
            tmp_path,
            "sliced-from-v2.gcode",
            content.gcode(marker="v2"),
            SourceDesign(v2.sha256),
        )
        assert gcode.design_version_id == v2.design_version_id


class TestCreatingVersions:
    def test_a_new_version_records_its_parent_without_activating(
        self, db_session: Session, first, tmp_path: Path
    ) -> None:
        model, row = first
        v2_file = _persist(
            db_session,
            model,
            tmp_path,
            "bracket-light.stl",
            content.binary_stl(triangles=4),
            _new((row.design_version_id,), "Light"),
        )
        db_session.refresh(model)

        v1, v2 = _versions(db_session, model)
        assert (v2.number, v2.label) == (2, "Light")
        assert model.active_design_version_id == v1.id
        assert v2_file.design_version_id == v2.id
        assert _parents(db_session, v2) == [v1.id]
        assert db_session.get(DesignSourceHash, v2_file.sha256).design_version_id == (
            v2.id
        )

    def test_versions_form_a_graph_with_ordered_parents(
        self, db_session: Session, first, tmp_path: Path
    ) -> None:
        model, row = first
        v1 = row.design_version_id
        v2 = _persist(
            db_session,
            model,
            tmp_path,
            "a.stl",
            content.binary_stl(triangles=5),
            _new((v1,)),
        ).design_version_id
        v3 = _persist(
            db_session,
            model,
            tmp_path,
            "b.stl",
            content.binary_stl(triangles=6),
            _new((v1,)),
        ).design_version_id
        merged = _persist(
            db_session,
            model,
            tmp_path,
            "c.stl",
            content.binary_stl(triangles=7),
            _new((v3, v2)),
        )

        version = db_session.get(DesignVersion, merged.design_version_id)
        assert version is not None and version.number == 4
        assert _parents(db_session, version) == [v3, v2]

    @pytest.mark.parametrize(
        ("parents", "code"),
        [
            ((), "design_version_parents_required"),
            ("duplicate", "design_version_parent_duplicate"),
            ((999_999,), "design_version_parent_not_found"),
            ("nine", "design_version_parents_limit"),
        ],
    )
    def test_refuses_parents_that_do_not_describe_this_models_history(
        self, db_session: Session, first, tmp_path: Path, parents, code: str
    ) -> None:
        model, row = first
        v1 = row.design_version_id
        requested = {"duplicate": (v1, v1), "nine": (v1,) * 9}.get(parents, parents)

        with pytest.raises(OperationError) as refused:
            _persist(
                db_session,
                model,
                tmp_path,
                "next.stl",
                content.binary_stl(triangles=8),
                _new(requested),
            )

        assert refused.value.code == code
        assert len(_versions(db_session, model)) == 1
        assert db_session.exec(select(File).where(File.model_id == model.id)).all() == [
            row
        ]

    def test_refuses_a_parent_from_another_model(
        self, db_session: Session, first, tmp_path: Path
    ) -> None:
        model, _ = first
        other = build_model(db_session, "Other")
        foreign = build_design_version(db_session, other)

        with pytest.raises(OperationError) as refused:
            _persist(
                db_session,
                model,
                tmp_path,
                "next.stl",
                content.binary_stl(triangles=9),
                _new((foreign.id,)),
            )

        assert refused.value.code == "design_version_parent_not_found"

    def test_geometry_this_model_already_owns_is_a_duplicate(
        self, db_session: Session, first, tmp_path: Path
    ) -> None:
        model, row = first
        with pytest.raises(OperationError) as refused:
            _persist(
                db_session,
                model,
                tmp_path,
                "copy.stl",
                content.binary_stl(triangles=2),
                _new((row.design_version_id,)),
            )
        assert refused.value.code == "design_version_duplicate"

    def test_geometry_another_model_owns_is_never_merged(
        self, db_session: Session, first, tmp_path: Path
    ) -> None:
        model, row = first
        data = content.binary_stl(triangles=11)
        other, _ = ingestion.resolve_or_create_model(
            db_session, dedup_hash=hashlib.sha256(data).hexdigest(), model_name="Other"
        )

        with pytest.raises(OperationError) as refused:
            _persist(
                db_session,
                model,
                tmp_path,
                "theirs.stl",
                data,
                _new((row.design_version_id,)),
            )

        assert refused.value.code == "design_source_conflict"
        assert db_session.get(DesignSourceHash, other.hash).model_id == other.id

    def test_sliced_output_cannot_found_a_version(
        self, db_session: Session, first, tmp_path: Path
    ) -> None:
        model, row = first
        with pytest.raises(OperationError) as refused:
            _persist(
                db_session,
                model,
                tmp_path,
                "plate.gcode",
                content.gcode(marker="found"),
                _new((row.design_version_id,)),
            )
        assert refused.value.code == "design_version_geometry_required"

    def test_a_retry_with_the_same_key_returns_the_published_version(
        self, db_session: Session, first, tmp_path: Path
    ) -> None:
        model, row = first
        data = content.binary_stl(triangles=12)
        once = _persist(
            db_session,
            model,
            tmp_path,
            "retry.stl",
            data,
            _new((row.design_version_id,)),
            ingestion_key="design-version:retry",
        )
        twice = _persist(
            db_session,
            model,
            tmp_path,
            "retry.stl",
            data,
            _new((row.design_version_id,)),
            ingestion_key="design-version:retry",
        )

        assert twice.id == once.id
        assert len(_versions(db_session, model)) == 2

    def test_a_failed_record_leaves_no_version_without_its_file(
        self, db_session: Session, first, tmp_path: Path, monkeypatch
    ) -> None:
        model, row = first

        def fail(*_args, **_kwargs):
            raise RuntimeError("metadata write failed")

        monkeypatch.setattr(ingestion, "apply_volume", fail)
        with pytest.raises(RuntimeError, match="metadata write failed"):
            _persist(
                db_session,
                model,
                tmp_path,
                "broken.stl",
                content.binary_stl(triangles=13),
                _new((row.design_version_id,)),
            )

        assert len(_versions(db_session, model)) == 1
        db_session.refresh(model)
        assert model.next_design_version_number == 2

    def test_a_g_code_for_a_model_with_several_versions_needs_its_version(
        self, db_session: Session, first, tmp_path: Path
    ) -> None:
        model, row = first
        _persist(
            db_session,
            model,
            tmp_path,
            "second.stl",
            content.binary_stl(triangles=14),
            _new((row.design_version_id,)),
        )

        with pytest.raises(OperationError) as refused:
            design_versions.revision_target(db_session, model.id, None)

        assert refused.value.code == "design_version_required"
        assert design_versions.revision_target(
            db_session, model.id, row.design_version_id
        ) == ExistingDesign(row.design_version_id)


class TestSchemaRefusals:
    """The database refuses an impossible history on its own."""

    def test_a_parent_must_be_an_earlier_version(
        self, db_session: Session, make_model
    ) -> None:
        model = make_model()
        v1 = build_design_version(db_session, model)
        v2 = build_design_version(db_session, model, parents=(v1,))
        db_session.add(
            DesignVersionParent(
                model_id=model.id,
                version_id=v1.id,
                parent_version_id=v2.id,
                position=0,
            )
        )
        with pytest.raises(IntegrityError):
            db_session.flush()
        db_session.rollback()

    def test_an_edge_never_crosses_models(
        self, db_session: Session, make_model
    ) -> None:
        mine, theirs = make_model(), make_model()
        foreign = build_design_version(db_session, theirs)
        later = build_design_version(db_session, mine)
        db_session.add(
            DesignVersionParent(
                model_id=mine.id,
                version_id=later.id,
                parent_version_id=foreign.id,
                position=0,
            )
        )
        with pytest.raises(IntegrityError):
            db_session.flush()
        db_session.rollback()

    def test_a_number_is_never_reused(self, db_session: Session, make_model) -> None:
        model = make_model()
        build_design_version(db_session, model)
        with pytest.raises(IntegrityError):
            build_design_version(db_session, model, number=1)
        db_session.rollback()

    def test_an_artifact_never_joins_another_models_version(
        self, db_session: Session, make_model
    ) -> None:
        mine, theirs = make_model(), make_model()
        foreign = build_design_version(db_session, theirs)
        with pytest.raises(IntegrityError):
            build_file(db_session, mine, design_version=foreign)
        db_session.rollback()


class TestConcurrentVersions:
    def test_concurrent_new_versions_get_distinct_numbers(
        self, tmp_path: Path, storage
    ) -> None:
        engine = create_engine(
            f"sqlite:///{tmp_path / 'versions.sqlite'}",
            connect_args={"check_same_thread": False},
        )
        event.listen(engine, "connect", _set_sqlite_pragmas)
        SQLModel.metadata.create_all(engine)
        with Session(engine) as session:
            model = build_model(session, name="Race", slug="race", hash="c" * 64)
            v1 = build_design_version(session, model)
            model_id, v1_id = model.id, v1.id
        session_factory = SQLiteSessionFactory(engine)
        start = threading.Barrier(3)
        errors: list[BaseException] = []

        def publish(index: int) -> None:
            try:
                path, digest = _staged(
                    tmp_path,
                    f"race-{index}.stl",
                    content.binary_stl(triangles=20 + index),
                )
                with Session(engine) as session:
                    row = session.get(Model, model_id)
                    assert row is not None
                    start.wait(timeout=5)
                    ingestion.persist_artifact(
                        session,
                        ingestion.ArtifactCommand(
                            model=row,
                            staged_path=path,
                            original_filename=path.name,
                            file_type=FileType.STL,
                            blob_hash=digest,
                            design=NewDesign(parent_ids=(v1_id,), source_sha256=digest),
                        ),
                        session_factory=session_factory,
                    )
            except BaseException as exc:  # pragma: no cover - asserted below
                errors.append(exc)

        threads = [threading.Thread(target=publish, args=(i,)) for i in range(2)]
        for thread in threads:
            thread.start()
        start.wait(timeout=5)
        for thread in threads:
            thread.join(timeout=15)
        try:
            assert errors == []
            with Session(engine) as session:
                numbers = session.exec(
                    select(DesignVersion.number)
                    .where(DesignVersion.model_id == model_id)
                    .order_by(DesignVersion.number)
                ).all()
                assert numbers == [1, 2, 3]
                assert session.get(Model, model_id).active_design_version_id == v1_id
        finally:
            engine.dispose()


class TestRecommendationPerVersion:
    def test_each_version_keeps_its_own_recommended_revision(
        self, db_session: Session, first, tmp_path: Path
    ) -> None:
        model, row = first
        v2_file = _persist(
            db_session,
            model,
            tmp_path,
            "v2.stl",
            content.binary_stl(triangles=15),
            _new((row.design_version_id,)),
        )
        g1 = _persist(
            db_session,
            model,
            tmp_path,
            "v1.gcode",
            content.gcode(marker="v1"),
            ExistingDesign(row.design_version_id),
        )
        g2 = _persist(
            db_session,
            model,
            tmp_path,
            "v2.gcode",
            content.gcode(marker="v2"),
            ExistingDesign(v2_file.design_version_id),
        )

        assert (g1.is_recommended, g2.is_recommended) == (True, True)
        assert (g1.design_version_id, g2.design_version_id) == (
            row.design_version_id,
            v2_file.design_version_id,
        )

    def test_deleting_the_recommended_revision_promotes_within_its_version(
        self, db_session: Session, make_model, make_user
    ) -> None:
        from app.modules.library.revisions import remove_revision

        model = make_model()
        v1 = build_design_version(db_session, model)
        v2 = build_design_version(db_session, model, parents=(v1,))
        older = build_file(db_session, model, design_version=v1)
        recommended = build_file(db_session, model, design_version=v1, recommended=True)
        other_version = build_file(
            db_session, model, design_version=v2, recommended=True
        )

        remove_revision(db_session, make_user(superuser=True), model.id, recommended.id)

        for row in (older, other_version):
            db_session.refresh(row)
        assert older.is_recommended is True
        assert other_version.is_recommended is True

    def test_a_version_without_live_g_code_has_no_recommendation(
        self, db_session: Session, make_model, make_user
    ) -> None:
        from app.modules.library.revisions import remove_revision

        model = make_model()
        v1 = build_design_version(db_session, model)
        v2 = build_design_version(db_session, model, parents=(v1,))
        only = build_file(db_session, model, design_version=v2, recommended=True)
        survivor = build_file(db_session, model, design_version=v1, recommended=True)

        remove_revision(db_session, make_user(superuser=True), model.id, only.id)

        db_session.refresh(survivor)
        assert survivor.is_recommended is True
        assert not db_session.exec(
            select(File).where(
                File.design_version_id == v2.id,
                File.is_recommended == True,  # noqa: E712
            )
        ).all()


class TestActivation:
    def test_only_an_explicit_activation_switches_the_library(
        self, db_session: Session, make_model, make_user
    ) -> None:
        model = make_model()
        v1 = build_design_version(db_session, model)
        v2 = build_design_version(db_session, model, parents=(v1,))
        build_file(db_session, model, design_version=v2, filename="v2.stl")
        db_session.refresh(model)
        assert model.active_design_version_id == v1.id

        design_versions.activate(
            db_session,
            make_user(superuser=True),
            model.id,
            v2.id,
            expected_active_version_id=v1.id,
        )

        db_session.refresh(model)
        assert model.active_design_version_id == v2.id

    def test_activating_the_active_version_releases_the_writer(
        self, db_session: Session, make_model, make_user
    ) -> None:
        """A no-op activation must not keep SQLite's writer for the request."""
        model = make_model()
        v1 = build_design_version(db_session, model)
        actor = make_user(superuser=True)
        db_session.commit()

        returned = design_versions.activate(
            db_session, actor, model.id, v1.id, expected_active_version_id=v1.id
        )

        assert not db_session.in_transaction()
        assert returned.active_design_version_id == v1.id

    def test_a_stale_expected_version_is_refused(
        self, db_session: Session, make_model, make_user
    ) -> None:
        model = make_model()
        v1 = build_design_version(db_session, model)
        v2 = build_design_version(db_session, model, parents=(v1,))
        v3 = build_design_version(db_session, model, parents=(v1,), activate=True)

        with pytest.raises(OperationError) as refused:
            design_versions.activate(
                db_session,
                make_user(superuser=True),
                model.id,
                v2.id,
                expected_active_version_id=v1.id,
            )

        assert refused.value.code == "design_version_active_changed"
        db_session.refresh(model)
        assert model.active_design_version_id == v3.id

    def test_an_archived_version_cannot_be_activated(
        self, db_session: Session, make_model, make_user
    ) -> None:
        model = make_model()
        v1 = build_design_version(db_session, model)
        v2 = build_design_version(db_session, model, parents=(v1,), archived=True)

        with pytest.raises(OperationError) as refused:
            design_versions.activate(
                db_session,
                make_user(superuser=True),
                model.id,
                v2.id,
                expected_active_version_id=v1.id,
            )
        assert refused.value.code == "design_version_archived"

    def test_a_viewer_cannot_activate(
        self, db_session: Session, make_model, make_user, make_collection, grant_role
    ) -> None:
        from app.db.models import CollectionRole

        shelf = make_collection("Shelf")
        model = make_model(collection=shelf)
        v1 = build_design_version(db_session, model)
        v2 = build_design_version(db_session, model, parents=(v1,))
        viewer = make_user()
        grant_role(viewer, shelf, CollectionRole.VIEW)

        with pytest.raises(OperationError) as refused:
            design_versions.activate(
                db_session, viewer, model.id, v2.id, expected_active_version_id=v1.id
            )
        assert refused.value.code == "collection_permission_denied"
        db_session.refresh(model)
        assert model.active_design_version_id == v1.id

    def test_activation_keeps_queued_jobs_on_their_exact_artifacts(
        self, db_session: Session, make_model, make_user
    ) -> None:
        model = make_model()
        v1 = build_design_version(db_session, model)
        v2 = build_design_version(db_session, model, parents=(v1,))
        queued_file = build_file(db_session, model, design_version=v1, recommended=True)
        printer = build_printer(db_session)
        job = build_print_job(
            db_session, queued_file, printer=printer, state=PrintJobState.QUEUED
        )

        design_versions.activate(
            db_session,
            make_user(superuser=True),
            model.id,
            v2.id,
            expected_active_version_id=v1.id,
        )

        db_session.refresh(job)
        assert job.file_id == queued_file.id

    def test_activation_moves_the_thumbnail_to_the_active_version(
        self, db_session: Session, make_model, make_user
    ) -> None:
        model = make_model()
        v1 = build_design_version(db_session, model)
        v2 = build_design_version(db_session, model, parents=(v1,))
        old = build_file(db_session, model, design_version=v1, filename="a.stl")
        new = build_file(db_session, model, design_version=v2, filename="b.stl")
        old.thumbnail_path = "thumbs/a.webp"
        new.thumbnail_path = "thumbs/b.webp"
        model.thumbnail_file_id, model.thumbnail_path = old.id, old.thumbnail_path
        db_session.add_all([old, new, model])
        db_session.commit()

        design_versions.activate(
            db_session,
            make_user(superuser=True),
            model.id,
            v2.id,
            expected_active_version_id=v1.id,
        )

        db_session.refresh(model)
        assert (model.thumbnail_file_id, model.thumbnail_path) == (
            new.id,
            "thumbs/b.webp",
        )

    def test_the_active_version_cannot_be_archived(
        self, db_session: Session, make_model, make_user
    ) -> None:
        model = make_model()
        v1 = build_design_version(db_session, model)
        with pytest.raises(OperationError) as refused:
            design_versions.update_version(
                db_session,
                make_user(superuser=True),
                model.id,
                v1.id,
                fields={"archived"},
                label=None,
                notes=None,
                archived=True,
            )
        assert refused.value.code == "design_version_active_archive"


class TestHistoryRead:
    def test_a_page_names_parents_beyond_it(
        self, db_session: Session, make_model
    ) -> None:
        model = make_model()
        v1 = build_design_version(db_session, model, label="Original")
        v2 = build_design_version(db_session, model, parents=(v1,))
        build_design_version(db_session, model, parents=(v2, v1))
        db_session.refresh(model)

        page = design_history.history(db_session, model, limit=2)

        assert [item.number for item in page.items] == [3, 2]
        assert page.next_before == 2 and page.total == 3
        assert [parent.number for parent in page.items[0].parents] == [2, 1]
        rest = design_history.history(db_session, model, limit=2, before=2)
        assert [item.number for item in rest.items] == [1]
        assert rest.items[0].is_active and rest.next_before is None

    def test_counts_prints_of_each_versions_own_artifacts(
        self, db_session: Session, make_model
    ) -> None:
        model = make_model()
        v1 = build_design_version(db_session, model)
        v2 = build_design_version(db_session, model, parents=(v1,))
        gcode = build_file(db_session, model, design_version=v2, recommended=True)
        printer = build_printer(db_session)
        for state in (PrintJobState.COMPLETED, PrintJobState.FAILED):
            build_print_job(db_session, gcode, printer=printer, state=state)
        db_session.refresh(model)

        newest, oldest = design_history.history(db_session, model).items

        assert (newest.prints.completed, newest.prints.failed) == (1, 1)
        assert newest.recommended_file_id == gcode.id
        assert (oldest.prints.completed, oldest.prints.failed) == (0, 0)

    def test_counts_a_print_marked_bad_as_failed(
        self, db_session: Session, make_model, make_print_review
    ) -> None:
        model = make_model()
        version = build_design_version(db_session, model)
        gcode = build_file(db_session, model, design_version=version)
        make_print_review(
            build_print_job(db_session, gcode, state=PrintJobState.COMPLETED)
        )
        db_session.refresh(model)

        [read] = design_history.history(db_session, model).items

        assert (read.prints.completed, read.prints.failed) == (0, 1)


def _versioned_with_prints(session: Session, model, printer, *, versions: int) -> None:
    parent = None
    for _ in range(versions):
        version = build_design_version(
            session, model, parents=(parent,) if parent else ()
        )
        build_file(session, model, design_version=version, filename="part.stl")
        gcode = build_file(
            session,
            model,
            design_version=version,
            file_type=FileType.GCODE,
            recommended=True,
            metadata={"filament_weight_g": 12.0, "estimated_time_s": 600},
        )
        build_print_job(session, gcode, printer=printer, state=PrintJobState.COMPLETED)
        parent = version

    def test_names_the_author_of_each_version(
        self, db_session: Session, make_model
    ) -> None:
        author = build_user(db_session)
        model = make_model()
        build_design_version(db_session, model, created_by=author.id)
        db_session.refresh(model)

        [only] = design_history.history(db_session, model).items

        assert only.created_by_name == author.username


@pytest.mark.usefixtures("no_planner_statistics")
class TestHistoryReadScaling:
    """The history page costs the same however large the library around it grows."""

    @pytest.mark.parametrize("statistics", ("none", "small"))
    def test_reads_only_the_requested_models_history(
        self, db_session: Session, make_model, statistics: str
    ) -> None:
        printer = build_printer(db_session)
        target = make_model()
        _versioned_with_prints(db_session, target, printer, versions=4)
        if statistics == "small":
            db_session.connection().exec_driver_sql("ANALYZE")
        db_session.expire_all()
        model = db_session.get(Model, target.id)
        with sqlite_work(db_session) as small:
            before = design_history.history(db_session, model)

        for _ in range(150):
            _versioned_with_prints(db_session, make_model(), printer, versions=2)
        db_session.commit()
        db_session.expire_all()
        model = db_session.get(Model, target.id)
        with query_plans(db_session) as plans:
            with sqlite_work(db_session) as large:
                after = design_history.history(db_session, model)

        scans = [
            plan
            for plan in plans
            if plan.startswith("SCAN")
            and any(
                table in plan
                for table in (
                    "files",
                    "print_jobs",
                    "design_versions",
                    "design_version_parents",
                    "models",
                    "metadata",
                )
            )
        ]
        assert not scans, scans
        assert (
            [item.number for item in before.items]
            == [item.number for item in after.items]
            == [4, 3, 2, 1]
        )
        assert all(item.prints.completed == 1 for item in after.items)
        assert large.instructions <= max(1000, small.instructions * 2)

    def test_a_page_costs_the_same_number_of_reads_at_any_length(
        self, db_session: Session, make_model
    ) -> None:
        printer = build_printer(db_session)
        short, long = make_model(), make_model()
        _versioned_with_prints(db_session, short, printer, versions=2)
        _versioned_with_prints(db_session, long, printer, versions=40)
        statements: list[str] = []

        def record(conn, cursor, statement, *args) -> None:
            statements.append(statement)

        engine = db_session.get_bind()
        counts = []
        for model in (short, long):
            db_session.expire_all()
            fresh = db_session.get(Model, model.id)
            statements.clear()
            event.listen(engine, "before_cursor_execute", record)
            try:
                design_history.history(db_session, fresh)
            finally:
                event.remove(engine, "before_cursor_execute", record)
            counts.append(len(statements))

        assert counts[0] == counts[1], counts


_LARGE_TABLES = (
    "files",
    "print_jobs",
    "models",
    "design_versions",
    "design_version_parents",
    "design_source_hashes",
    "metadata",
    "share_links",
)


def _full_scans(plans: list[str]) -> list[str]:
    return [
        plan
        for plan in plans
        if plan.startswith("SCAN") and plan.split()[1] in _LARGE_TABLES
    ]


@pytest.mark.usefixtures("no_planner_statistics")
class TestVersionOperationsStayBounded:
    """Every version operation seeks its own rows, whatever the library's size.

    Run without planner statistics, as on a freshly installed vault, where a
    lone index on the version loses to the live-row index and walks the vault.
    """

    @pytest.fixture
    def library(self, db_session: Session, make_model, make_user):
        printer = build_printer(db_session)
        for _ in range(200):
            _versioned_with_prints(db_session, make_model(), printer, versions=1)
        model = make_model()
        _versioned_with_prints(db_session, model, printer, versions=3)
        db_session.commit()
        db_session.expire_all()
        model = db_session.get(Model, model.id)
        versions = _versions(db_session, model)
        return model, versions, printer, make_user(superuser=True)

    def test_activation_reads_only_this_models_rows(self, db_session: Session, library):
        model, versions, _printer, admin = library
        with query_plans(db_session) as plans:
            design_versions.activate(
                db_session,
                admin,
                model.id,
                versions[0].id,
                expected_active_version_id=model.active_design_version_id,
            )
            design_history.version_read(db_session, model, versions[0].id)

        assert not _full_scans(plans), plans

    def test_print_options_for_one_version(self, db_session: Session, library):
        from app.modules.printing.print_options import print_options

        model, versions, printer, _admin = library
        with query_plans(db_session) as plans:
            print_options(
                db_session,
                model.id,
                printer,
                design_version_id=versions[1].id,
                cost_basis="material",
                limit=5,
            )

        assert not _full_scans(plans), plans

    def test_deleting_a_recommended_revision(self, db_session: Session, library):
        from app.modules.library.revisions import remove_revision

        model, versions, _printer, admin = library
        recommended = db_session.exec(
            select(File).where(
                File.design_version_id == versions[2].id,
                File.is_recommended == True,  # noqa: E712
            )
        ).one()
        with query_plans(db_session) as plans:
            remove_revision(db_session, admin, model.id, recommended.id)

        assert not _full_scans(plans), plans

    def test_preflight_of_new_geometry(self, db_session: Session, library):
        model, versions, _printer, admin = library
        with query_plans(db_session) as plans:
            design_versions.preflight(
                db_session,
                admin,
                model.id,
                sha256="f" * 64,
                parent_ids=(versions[0].id,),
                can_view=lambda _collection: True,
            )

        assert not _full_scans(plans), plans


class TestPurge:
    def test_purging_a_model_removes_its_whole_history(
        self, db_session: Session, make_model
    ) -> None:
        from app.modules.library.trash import hard_delete_model

        model = make_model(trashed=True)
        v1 = build_design_version(db_session, model)
        build_design_version(db_session, model, parents=(v1,))
        model_id, model_hash = model.id, model.hash

        hard_delete_model(db_session, model)
        db_session.commit()

        assert db_session.get(DesignSourceHash, model_hash) is None
        assert not db_session.exec(
            select(DesignVersion).where(DesignVersion.model_id == model_id)
        ).all()


class TestRemoval:
    """A mistaken version can be taken back while nothing depends on it."""

    def test_a_mistaken_version_gives_its_geometry_back(
        self, db_session: Session, first, make_user, tmp_path: Path
    ) -> None:
        model, original = first
        v1 = original.design_version_id
        data = content.binary_stl(triangles=7)
        wrong = _persist(db_session, model, tmp_path, "other.stl", data, _new((v1,)))
        mistaken, digest = wrong.design_version_id, wrong.sha256

        design_versions.remove_version(
            db_session, make_user(superuser=True), model.id, mistaken
        )

        assert db_session.get(DesignVersion, mistaken) is None
        assert db_session.get(File, wrong.id) is None
        assert design_versions.model_for_source(db_session, digest) is None
        other, created = ingestion.resolve_or_create_model(
            db_session, dedup_hash=digest, model_name="Where it belongs"
        )
        assert created and other.id != model.id

    def test_a_removed_number_is_never_given_again(
        self, db_session: Session, make_model, make_user
    ) -> None:
        model = make_model()
        v1 = build_design_version(db_session, model)
        v2 = build_design_version(db_session, model, parents=(v1,))

        design_versions.remove_version(
            db_session, make_user(superuser=True), model.id, v2.id
        )
        v3 = build_design_version(db_session, model, parents=(v1,))

        assert v3.number == 3

    def test_the_active_version_stays(
        self, db_session: Session, make_model, make_user
    ) -> None:
        model = make_model()
        v1 = build_design_version(db_session, model)

        with pytest.raises(OperationError) as refused:
            design_versions.remove_version(
                db_session, make_user(superuser=True), model.id, v1.id
            )

        assert refused.value.code == "design_version_active_remove"
        assert db_session.get(DesignVersion, v1.id) is not None

    def test_a_version_others_are_based_on_stays(
        self, db_session: Session, make_model, make_user
    ) -> None:
        model = make_model()
        v1 = build_design_version(db_session, model)
        v2 = build_design_version(db_session, model, parents=(v1,))
        build_design_version(db_session, model, parents=(v2,))

        with pytest.raises(OperationError) as refused:
            design_versions.remove_version(
                db_session, make_user(superuser=True), model.id, v2.id
            )

        assert refused.value.code == "design_version_has_children"

    @pytest.mark.parametrize("trashed", [False, True])
    def test_a_version_with_g_code_stays(
        self, db_session: Session, make_model, make_user, trashed: bool
    ) -> None:
        model = make_model()
        v1 = build_design_version(db_session, model)
        v2 = build_design_version(db_session, model, parents=(v1,))
        build_file(
            db_session,
            model,
            design_version=v2,
            file_type=FileType.GCODE,
            trashed=trashed,
        )

        with pytest.raises(OperationError) as refused:
            design_versions.remove_version(
                db_session, make_user(superuser=True), model.id, v2.id
            )

        assert refused.value.code == "design_version_has_revisions"

    def test_a_version_with_prints_stays(
        self, db_session: Session, make_model, make_user
    ) -> None:
        model = make_model()
        v1 = build_design_version(db_session, model)
        v2 = build_design_version(db_session, model, parents=(v1,))
        mesh = build_file(db_session, model, design_version=v2, filename="v2.stl")
        build_print_job(db_session, mesh, printer=build_printer(db_session))

        with pytest.raises(OperationError) as refused:
            design_versions.remove_version(
                db_session, make_user(superuser=True), model.id, v2.id
            )

        assert refused.value.code == "design_version_has_prints"

    def test_a_version_a_share_link_shows_stays(
        self, db_session: Session, make_model, make_user
    ) -> None:
        model = make_model()
        v1 = build_design_version(db_session, model)
        v2 = build_design_version(db_session, model, parents=(v1,))
        build_share_link(db_session, model, design_version_id=v2.id)

        with pytest.raises(OperationError) as refused:
            design_versions.remove_version(
                db_session, make_user(superuser=True), model.id, v2.id
            )

        assert refused.value.code == "design_version_shared"

    def test_a_viewer_cannot_remove(
        self, db_session: Session, make_model, make_user, make_collection, grant_role
    ) -> None:
        from app.db.models import CollectionRole

        shelf = make_collection("Shelf")
        model = make_model(collection=shelf)
        v1 = build_design_version(db_session, model)
        v2 = build_design_version(db_session, model, parents=(v1,))
        viewer = make_user()
        grant_role(viewer, shelf, CollectionRole.VIEW)

        with pytest.raises(OperationError) as refused:
            design_versions.remove_version(db_session, viewer, model.id, v2.id)

        assert refused.value.code == "collection_permission_denied"
        assert db_session.get(DesignVersion, v2.id) is not None


class TestSourceIdentity:
    def test_the_identity_table_resolves_a_model_whose_row_predates_it(
        self, db_session: Session, make_model
    ) -> None:
        """A Model whose identity row is missing is still found by its key."""
        model = make_model()
        db_session.exec(
            text("DELETE FROM design_source_hashes WHERE sha256 = :h").bindparams(
                h=model.hash
            )
        )
        db_session.commit()

        assert design_versions.model_for_source(db_session, model.hash).id == model.id
