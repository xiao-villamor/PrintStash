"""Batch edits decide each Model's version in one statement on PostgreSQL too.

The set-based claim compares (id, version, history) rows and returns the winners. The
two databases plan and lock that differently: PostgreSQL lets another editor hold one
of the rows, so the claim has to wait for that editor, look at the row again, and
report that Model alone. A full selection also has to fit in one statement.
"""

from __future__ import annotations

from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from time import monotonic

import pytest
from sqlalchemy import Engine, text
from sqlmodel import Session, col, func, select

from app.api.v1.taxonomy import delete_collection
from app.core.errors import OperationError
from app.db.migrate import run_migrations
from app.db.models import (
    CollectionPermission,
    CollectionRole,
    ExternalLibraryTombstone,
    Model,
    ModelTagLink,
    SearchProjectionRequest,
    User,
)
from app.db.projections import bind_content_projection
from app.db.session import create_engine
from app.db.url import normalize_database_url
from app.modules.library.commands import (
    batch_delete_models,
    batch_move_models,
    batch_tag_models,
)
from app.modules.search.projection import LibraryProjection
from app.schemas.editing import EditingBase
from app.schemas.models import (
    ModelBatchDelete,
    ModelBatchMove,
    ModelBatchTags,
    ModelEditBatchResult,
)
from tests.containers import fresh_postgres_database
from tests.factories import (
    build_collection,
    build_external_library,
    build_file,
    build_model,
    build_user,
    grant_collection_role,
)

MAX_BATCH = 500


@pytest.fixture
def engine() -> Iterator[Engine]:
    url = normalize_database_url(fresh_postgres_database("batch_edits"))
    run_migrations(url)
    engine = create_engine(url)
    try:
        yield engine
    finally:
        engine.dispose()


@pytest.fixture
def searchable() -> Iterator[None]:
    previous = bind_content_projection(LibraryProjection())
    yield
    bind_content_projection(previous)


def _wait_for_lock_waiter(engine: Engine) -> None:
    deadline = monotonic() + 15
    with engine.connect() as probe:
        while not probe.execute(
            text(
                "SELECT count(*) FROM pg_stat_activity"
                " WHERE wait_event_type = 'Lock' AND datname = current_database()"
            )
        ).scalar_one():
            assert monotonic() < deadline, "the batch never waited for the editor"


def _versions(session: Session) -> dict[int, EditingBase]:
    return {
        model_id: EditingBase(edit_version=version, edit_epoch=epoch)
        for model_id, version, epoch in session.exec(
            select(
                col(Model.id), col(Model.edit_version), col(Model.edit_epoch)
            ).order_by(col(Model.id))
        )
    }


def _tag(engine: Engine, versions: dict[int, EditingBase]) -> ModelEditBatchResult:
    with Session(engine) as session:
        return batch_tag_models(
            ModelBatchTags(
                model_ids=list(versions), expected_versions=versions, add=["Batch"]
            ),
            session.exec(select(User)).one(),
            session,
        )


class TestBatchEditsOnPostgres:
    def test_waits_for_an_editor_that_holds_one_model(self, engine: Engine) -> None:
        with Session(engine) as session:
            build_user(session, superuser=True)
            for n in range(3):
                build_model(session, f"Part {n}")
            versions = _versions(session)
        first, held, last = versions

        with Session(engine) as editor, ThreadPoolExecutor(max_workers=1) as pool:
            editor.get_one(Model, held).name = "Renamed meanwhile"
            editor.flush()
            answer = pool.submit(_tag, engine, versions)
            try:
                _wait_for_lock_waiter(engine)
            finally:
                editor.commit()
            result = answer.result(timeout=30)

        assert result.succeeded_ids == [first, last]
        assert [(row.model_id, row.reason) for row in result.failed] == [
            (held, "edit_conflict")
        ]
        with Session(engine) as session:
            assert session.get_one(Model, held).name == "Renamed meanwhile"
            linked = select(ModelTagLink.model_id).order_by(col(ModelTagLink.model_id))
            assert session.exec(linked).all() == [first, last]

    def test_refuses_an_editor_who_lost_access_while_it_waited(
        self, engine: Engine
    ) -> None:
        with Session(engine) as session:
            editor = build_user(session)
            shared = build_collection(session, "Shared")
            grant_collection_role(session, editor, shared, CollectionRole.EDIT)
            for n in range(2):
                build_model(session, f"Part {n}", collection=shared)
            versions = _versions(session)

        with Session(engine) as admin, ThreadPoolExecutor(max_workers=1) as pool:
            admin.exec(
                select(Model).where(Model.id == min(versions)).with_for_update()
            ).one()
            admin.delete(admin.exec(select(CollectionPermission)).one())
            admin.flush()
            answer = pool.submit(_tag, engine, versions)
            try:
                _wait_for_lock_waiter(engine)
            finally:
                admin.commit()
            with pytest.raises(OperationError, match="collection_permission_denied"):
                answer.result(timeout=30)

        with Session(engine) as session:
            assert _versions(session) == versions

    @pytest.mark.usefixtures("searchable")
    def test_edits_a_full_selection(self, engine: Engine) -> None:
        with Session(engine) as session:
            actor = build_user(session, superuser=True)
            destination = build_collection(session, "Destination")
            for n in range(MAX_BATCH):
                build_model(session, f"Part {n}")
            versions = _versions(session)

            moved = batch_move_models(
                ModelBatchMove(
                    model_ids=list(versions),
                    expected_versions=versions,
                    collection=destination.path,
                ),
                actor,
                session,
            )

            assert moved.succeeded_ids == list(versions)
            assert _versions(session) == {
                int(model_id): base
                for model_id, base in moved.succeeded_versions.items()
            }
            placed = select(func.count()).where(Model.collection_id == destination.id)
            assert session.exec(placed).one() == MAX_BATCH
            requested = select(func.count()).select_from(SearchProjectionRequest)
            assert session.exec(requested).one() >= MAX_BATCH

    @pytest.mark.parametrize("through", ["selection", "folder"])
    def test_suppresses_linked_sources_when_models_are_trashed(
        self, engine: Engine, tmp_path, through: str
    ) -> None:
        with Session(engine) as session:
            actor = build_user(session, superuser=True)
            folder = build_collection(session, "Linked")
            source = build_external_library(session, tmp_path)
            for n in range(3):
                build_file(
                    session,
                    build_model(session, f"Part {n}", collection=folder),
                    external=True,
                    external_library_id=source.id,
                    source_key=f"part-{n}.stl",
                )
            if through == "selection":
                batch_delete_models(
                    ModelBatchDelete(model_ids=list(_versions(session))), actor, session
                )
            else:
                assert folder.id is not None
                delete_collection(folder.id, True, actor, None, session)

        with Session(engine) as session:
            live = select(Model.id).where(col(Model.deleted_at).is_(None))
            assert session.exec(live).all() == []
            keys = session.exec(select(ExternalLibraryTombstone.source_key)).all()
            assert sorted(keys) == [f"part-{n}.stl" for n in range(3)]
