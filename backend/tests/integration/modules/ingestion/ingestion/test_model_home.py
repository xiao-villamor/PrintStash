"""A new Model is created in its Collection, never moved there afterwards.

Moving a Model into a Collection changes who may see it, so every open library
view has to assume its access changed and start over. An upload that created
the Model at the root and then moved it did that once per file, and left the
Model briefly visible at the root.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from sqlalchemy import event
from sqlmodel import Session

from app.core.time import utcnow
from app.db.models import FileType, Model
from app.modules.ingestion import ingestion
from app.modules.ingestion.known_files import Confirmation
from app.modules.library.model_views.browse import revision
from tests._env import use_local_storage
from tests.factories import library
from tests.factories.geometry import tetrahedron


def _staged(
    tmp_path: Path, name: str, collection: str | None, **options
) -> ingestion.StagedArtifact:
    source = tmp_path / f"{name}.stl"
    mesh = tetrahedron()
    mesh.apply_scale(len(name))  # distinct bytes per name, same bytes per twin
    source.write_bytes(mesh.export(file_type="stl"))
    return ingestion.StagedArtifact(
        source, source.name, name, FileType.STL, collection=collection, **options
    )


def _access(session: Session) -> str:
    session.commit()
    return revision(session).authorization_revision


class TestNewModelHome:
    def test_an_upload_into_a_collection_keeps_access(
        self, tmp_path: Path, db_session: Session
    ) -> None:
        use_local_storage(tmp_path)
        library.build_collection(db_session, "Brackets")
        before = _access(db_session)

        ingestion.commit_staged_artifact(
            _staged(tmp_path, "bracket", "Brackets"), ingestion_key="home-1"
        )

        assert _access(db_session) == before

    def test_an_upload_into_a_new_collection_keeps_access(
        self, tmp_path: Path, db_session: Session
    ) -> None:
        use_local_storage(tmp_path)
        before = _access(db_session)

        ingestion.commit_staged_artifact(
            _staged(tmp_path, "hinge", "Fresh/Hinges"), ingestion_key="home-2"
        )

        assert _access(db_session) == before

    def test_the_model_is_inserted_in_its_collection(
        self, tmp_path: Path, db_session: Session
    ) -> None:
        use_local_storage(tmp_path)
        moves: list[str] = []

        def record(_conn, _cursor, statement, *_rest) -> None:
            if statement.startswith("UPDATE models") and "collection_id" in statement:
                moves.append(statement)

        target = db_session.get_bind()
        event.listen(target, "before_cursor_execute", record)
        try:
            outcome = ingestion.commit_staged_artifact(
                _staged(tmp_path, "clip", "Clips"), ingestion_key="home-3"
            )
        finally:
            event.remove(target, "before_cursor_execute", record)

        model = db_session.get(Model, outcome.model_id)
        assert model is not None and model.collection_rel is not None
        assert (model.collection_rel.path, moves) == ("clips", [])

    def test_an_upload_without_a_collection_stays_at_the_root(
        self, tmp_path: Path, db_session: Session
    ) -> None:
        use_local_storage(tmp_path)

        outcome = ingestion.commit_staged_artifact(
            _staged(tmp_path, "loose", None), ingestion_key="home-4"
        )

        model = db_session.get(Model, outcome.model_id)
        assert model is not None and model.collection_id is None

    def test_a_duplicate_keeps_the_collection_it_already_had(
        self, tmp_path: Path, db_session: Session
    ) -> None:
        use_local_storage(tmp_path)
        first = ingestion.commit_staged_artifact(
            _staged(tmp_path, "twin", "Original"), ingestion_key="home-5"
        )

        again = ingestion.commit_staged_artifact(
            _staged(tmp_path, "twin", "Elsewhere"), ingestion_key="home-6"
        )

        model = db_session.get(Model, again.model_id)
        assert model is not None and model.collection_rel is not None
        assert (again.model_id, model.collection_rel.path) == (
            first.model_id,
            "original",
        )

    @pytest.mark.parametrize(
        ("target", "home"), [(None, None), ("Elsewhere", "elsewhere")]
    )
    def test_a_restored_duplicate_leaves_the_collection_deleted_after_it(
        self, tmp_path: Path, db_session: Session, target: str | None, home: str | None
    ) -> None:
        use_local_storage(tmp_path)
        first = ingestion.commit_staged_artifact(
            _staged(tmp_path, "orphan", "Original"), ingestion_key="home-10"
        )
        model = db_session.get(Model, first.model_id)
        assert model is not None and model.collection_rel is not None
        model.deleted_at = model.collection_rel.deleted_at = utcnow()
        db_session.commit()

        ingestion.commit_staged_artifact(
            _staged(
                tmp_path,
                "orphan",
                target,
                confirmation=Confirmation(first.model_id, restore=True),
            ),
            ingestion_key="home-11",
        )

        db_session.refresh(model)
        shelf = model.collection_rel
        assert (model.deleted_at, None if shelf is None else shelf.path) == (None, home)


class _Announcements:
    """Records every content change the commit announces to search."""

    def __init__(self) -> None:
        self.sources: list[tuple[str, int]] = []

    def refresh(self, _session: Session, sources) -> None:
        self.sources.extend((source.kind, source.id) for source in sources)


class TestTaxonomyReads:
    def test_the_collection_path_is_resolved_once(
        self, tmp_path: Path, db_session: Session
    ) -> None:
        use_local_storage(tmp_path)
        lookups: list[str] = []

        def record(_conn, _cursor, statement, *_rest) -> None:
            if "FROM collections" in statement and "collections.path = " in statement:
                lookups.append(statement)

        target = db_session.get_bind()
        event.listen(target, "before_cursor_execute", record)
        try:
            ingestion.commit_staged_artifact(
                _staged(tmp_path, "shelf", "Home/Storage/Shelves"),
                ingestion_key="home-7",
            )
        finally:
            event.remove(target, "before_cursor_execute", record)

        assert len(lookups) == 3

    def test_a_collection_adds_no_announcement(
        self, tmp_path: Path, db_session: Session
    ) -> None:
        from app.db.projections import bind_content_projection

        use_local_storage(tmp_path)
        announcements = _Announcements()
        previous = bind_content_projection(announcements)
        try:
            loose = ingestion.commit_staged_artifact(
                _staged(tmp_path, "hook", None), ingestion_key="home-8"
            )
            filed = ingestion.commit_staged_artifact(
                _staged(tmp_path, "hanger", "Hooks"), ingestion_key="home-9"
            )
        finally:
            bind_content_projection(previous)

        assert announcements.sources.count(
            ("model", filed.model_id)
        ) == announcements.sources.count(("model", loose.model_id))
