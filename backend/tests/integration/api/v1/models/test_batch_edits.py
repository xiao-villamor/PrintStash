"""What a batch edit owes each Model when it is written as a set.

A batch once read and wrote its Models one at a time. Writing them together must not
blur them: the version each one was selected at decides that Model alone, the rights of
the editor are read again before anything is saved, and the audit log, the Trash and the
linked sources hear about every Model as if it had been edited by itself.

The cost is the other half of the promise. A selection of 500 holds SQLite's only
writer once, so the number of statements may not follow the number of Models.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Iterator
from contextlib import contextmanager

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, event, text
from sqlmodel import Session, SQLModel, col, create_engine, select

from app.core.errors import OperationError
from app.db.models import (
    AuditLog,
    Collection,
    CollectionRole,
    ExternalLibraryTombstone,
    File,
    Model,
    ModelTagLink,
    MultipartModelChoice,
    SearchProjectionRequest,
    Tag,
    User,
)
from app.db.projections import bind_content_projection
from app.db.session import _set_sqlite_pragmas
from app.modules.administration.audit import install_audit_listeners
from app.modules.library.commands import batch_move_models, batch_tag_models
from app.modules.search.projection import LibraryProjection
from app.schemas.editing import EditingBase
from app.schemas.models import ModelBatchMove, ModelBatchTags, ModelEditBatchResult
from tests.factories import (
    build_collection,
    build_file,
    build_model,
    build_multipart_model,
    build_tag,
    build_user,
    grant_collection_role,
    tag_model,
)
from tests.factories.manufacturing import (
    build_multipart_model_choice,
    build_multipart_part,
)
from tests.fakes.sqlite_work import query_plans

MOVE = "/api/v1/models/batch/move"
TAGS = "/api/v1/models/batch/tags"
DELETE = "/api/v1/models/batch/delete"
EDITS = [
    pytest.param(MOVE, {"collection": "Destination"}, id="move"),
    pytest.param(TAGS, {"add": ["Batch tag"]}, id="tags"),
]


@pytest.fixture
def searchable() -> Iterator[None]:
    previous = bind_content_projection(LibraryProjection())
    yield
    bind_content_projection(previous)


@pytest.fixture
def linked(db_session: Session, make_external_library, tmp_path):
    source = make_external_library(tmp_path)

    def build(
        key: str | None, *, collection: Collection | None = None, **file
    ) -> Model:
        model = build_model(db_session, key or "Unkeyed", collection=collection)
        build_file(
            db_session,
            model,
            external=True,
            external_library_id=source.id,
            source_key=key,
            **file,
        )
        return model

    return build


@pytest.fixture
def edit(client: TestClient, auth_headers) -> Callable[..., dict]:
    def send(path: str, *models: Model, **changes) -> dict:
        response = client.post(
            path, headers=auth_headers, json=_payload(*models) | changes
        )
        assert response.status_code == 200, response.text
        return response.json()

    return send


def _base(model: Model) -> dict:
    return EditingBase.model_validate(model, from_attributes=True).model_dump()


def _payload(*models: Model) -> dict:
    return {
        "model_ids": [model.id for model in models],
        "expected_versions": {str(model.id): _base(model) for model in models},
    }


def _version(session: Session, model_id: int | None) -> int:
    session.expire_all()
    return session.get_one(Model, model_id).edit_version


def _audited(session: Session, action: str, resource: str) -> list[dict]:
    rows = session.exec(
        select(AuditLog)
        .where(AuditLog.action == action, AuditLog.resource_type == resource)
        .order_by(col(AuditLog.id))
    )
    return [{"id": row.resource_id, **json.loads(row.diff_json)} for row in rows]


def _suppressed(session: Session) -> dict[str, str | None]:
    session.expire_all()
    return {
        row.source_key: row.sha256
        for row in session.exec(
            select(ExternalLibraryTombstone).where(
                col(ExternalLibraryTombstone.cleared_at).is_(None)
            )
        )
    }


class TestBatchEditVersions:
    @pytest.mark.parametrize("path, changes", EDITS)
    def test_a_stale_model_in_the_middle_is_the_only_conflict(
        self, db_session: Session, edit, path: str, changes: dict
    ) -> None:
        build_collection(db_session, "Destination")
        before, stale, after = [build_model(db_session, f"Part {n}") for n in range(3)]
        payload = _payload(before, stale, after)
        stale.name = "Renamed elsewhere"
        db_session.add(stale)
        db_session.commit()
        kept = _version(db_session, stale.id)

        answer = edit(path, **payload, **changes)

        assert answer["succeeded_ids"] == [before.id, after.id]
        assert answer["failed"] == [{"model_id": stale.id, "reason": "edit_conflict"}]
        assert _version(db_session, stale.id) == kept
        assert (stale.name, stale.collection_id) == ("Renamed elsewhere", None)

    @pytest.mark.parametrize("path, changes", EDITS)
    def test_acknowledges_the_version_each_model_now_has(
        self, db_session: Session, edit, path: str, changes: dict
    ) -> None:
        build_collection(db_session, "Destination")
        models = [
            build_model(db_session, f"Part {version}", edit_version=version)
            for version in (1, 4, 9)
        ]

        answer = edit(path, *models, **changes)

        assert answer["succeeded_versions"] == {
            str(model.id): {
                "edit_version": _version(db_session, model.id),
                "edit_epoch": model.edit_epoch,
            }
            for model in models
        }

    def test_a_version_counts_only_for_the_model_it_was_read_from(
        self, db_session: Session, edit
    ) -> None:
        first = build_model(db_session, "First", edit_version=2)
        second = build_model(db_session, "Second", edit_version=5)
        swapped = {str(first.id): _base(second), str(second.id): _base(first)}

        answer = edit(TAGS, first, second, expected_versions=swapped, add=["Swapped"])

        assert answer["succeeded_ids"] == []
        assert [row["model_id"] for row in answer["failed"]] == [first.id, second.id]
        assert db_session.exec(select(ModelTagLink)).all() == []

    @pytest.mark.parametrize("path, changes", EDITS)
    def test_edits_every_model_for_a_client_without_versions(
        self, db_session: Session, edit, path: str, changes: dict
    ) -> None:
        build_collection(db_session, "Destination")
        models = [
            build_model(db_session, f"Part {version}", edit_version=version)
            for version in (1, 7)
        ]

        answer = edit(path, *models, expected_versions=None, **changes)

        assert (answer["succeeded_count"], answer["failed_count"]) == (2, 0)
        assert _version(db_session, models[0].id) > 1
        assert _version(db_session, models[1].id) > 7

    @pytest.mark.parametrize("path, changes", EDITS)
    def test_edits_a_model_named_twice_once(
        self, db_session: Session, edit, path: str, changes: dict
    ) -> None:
        build_collection(db_session, "Destination")
        named, other = build_model(db_session, "Named"), build_model(db_session)

        answer = edit(
            path, named, other, model_ids=[named.id, other.id, named.id], **changes
        )

        assert answer["succeeded_ids"] == [named.id, other.id]
        assert answer["succeeded_versions"][str(named.id)]["edit_version"] == 3


@pytest.fixture
def shared_library(tmp_path) -> Iterator[Engine]:
    engine = create_engine(
        f"sqlite:///{tmp_path / 'shared.sqlite'}",
        connect_args={"check_same_thread": False},
    )
    event.listen(engine, "connect", _set_sqlite_pragmas)
    SQLModel.metadata.create_all(engine)
    yield engine
    engine.dispose()


@contextmanager
def _committed_before_the_write(engine: Engine, change: str) -> Iterator[None]:
    """Commit *change* from another connection once the preflight has passed."""
    changes = [change]

    def commit_change(_conn, _cursor, statement, *_rest) -> None:
        if statement == "BEGIN IMMEDIATE" and changes:
            with engine.connect() as other:
                other.execute(text(changes.pop()))
                other.commit()

    event.listen(engine, "before_cursor_execute", commit_change)
    try:
        yield
        assert not changes, "the batch never reserved the writer"
    finally:
        event.remove(engine, "before_cursor_execute", commit_change)


class TestBatchEditRaces:
    @pytest.fixture
    def tag_as_editor(self, shared_library: Engine):
        with Session(shared_library) as session:
            editor = build_user(session, "editor")
            shared = build_collection(session, "Shared")
            private = build_collection(session, "Private")
            grant_collection_role(session, editor, shared, CollectionRole.EDIT)
            models = [
                build_model(session, f"Part {n}", collection=shared) for n in range(3)
            ]
            payload = _payload(*models)
            assert (editor.id, shared.id, private.id) == (1, 1, 2)
            assert payload["model_ids"] == [1, 2, 3]

        def tag(change: str) -> ModelEditBatchResult:
            with (
                _committed_before_the_write(shared_library, change),
                Session(shared_library) as session,
            ):
                return batch_tag_models(
                    ModelBatchTags(**payload, add=["Raced"]),
                    session.get_one(User, 1),
                    session,
                )

        return tag

    @pytest.mark.parametrize(
        "change",
        [
            pytest.param("DELETE FROM collection_permissions", id="access-removed"),
            pytest.param(
                "UPDATE collection_permissions SET role = 'VIEW'", id="now-a-viewer"
            ),
            pytest.param("UPDATE users SET is_active = 0", id="deactivated"),
            pytest.param("UPDATE users SET auth_version = 9", id="signed-out"),
            pytest.param(
                "UPDATE collections SET deleted_at = '2026-01-01 00:00:00.000000'"
                " WHERE id = 1",
                id="folder-trashed",
            ),
        ],
    )
    def test_refuses_an_editor_whose_access_changed_after_the_preflight(
        self, shared_library: Engine, tag_as_editor, change: str
    ) -> None:
        with pytest.raises(OperationError, match="collection_permission_denied"):
            tag_as_editor(change)

        with Session(shared_library) as session:
            assert session.exec(select(Model.edit_version)).all() == [1, 1, 1]
            assert session.exec(select(Tag)).all() == []

    @pytest.mark.parametrize(
        "change",
        [
            pytest.param("UPDATE models SET name = 'Raced' WHERE id = 2", id="edited"),
            pytest.param(
                "UPDATE models SET deleted_at = '2026-01-01 00:00:00.000000'"
                " WHERE id = 2",
                id="trashed",
            ),
            pytest.param(
                "UPDATE models SET collection_id = 2 WHERE id = 2",
                id="moved-out-of-reach",
            ),
        ],
    )
    def test_reports_a_model_changed_after_the_preflight_as_a_conflict(
        self, tag_as_editor, change: str
    ) -> None:
        result = tag_as_editor(change)

        assert result.succeeded_ids == [1, 3]
        assert [(row.model_id, row.reason) for row in result.failed] == [
            (2, "edit_conflict")
        ]

    def test_an_older_client_accepts_a_tag_another_editor_just_added(
        self, shared_library: Engine
    ) -> None:
        with Session(shared_library) as session:
            build_user(session, superuser=True)
            model = build_model(session)
            tag = build_tag(session, "Shared")
            assert (model.id, tag.id) == (1, 1)

        with (
            _committed_before_the_write(
                shared_library, "INSERT INTO model_tags VALUES (1, 1)"
            ),
            Session(shared_library) as session,
        ):
            result = batch_tag_models(
                ModelBatchTags(model_ids=[1], add=["Shared"]),
                session.get_one(User, 1),
                session,
            )

        assert result.succeeded_ids == [1]

    def test_audits_the_collection_a_racing_move_left(
        self, shared_library: Engine, audited
    ) -> None:
        with Session(shared_library) as session:
            build_user(session, superuser=True)
            for name in ("Source", "Elsewhere", "Destination"):
                build_collection(session, name)
            build_model(session, collection_id=1)

        with (
            _committed_before_the_write(
                shared_library, "UPDATE models SET collection_id = 2"
            ),
            Session(shared_library) as session,
        ):
            batch_move_models(
                ModelBatchMove(model_ids=[1], collection="Destination"),
                session.get_one(User, 1),
                session,
            )
            [moved] = _audited(session, "update", "models")

        assert moved["collection_id"] == {"before": 2, "after": 3}


@pytest.fixture
def audited() -> None:
    install_audit_listeners()


class TestBatchEditPermissions:
    def test_refuses_a_model_left_in_a_trashed_folder(
        self, client: TestClient, db_session: Session, auth_headers
    ) -> None:
        gone = build_collection(db_session, "Gone", trashed=True)
        model = build_model(db_session, collection=gone)

        response = client.post(
            TAGS, headers=auth_headers, json=_payload(model) | {"add": ["Tag"]}
        )

        assert response.status_code == 403, response.text
        assert response.json()["detail"] == "collection_permission_denied"

    @pytest.mark.parametrize(
        "inherited, status",
        [pytest.param(True, 200, id="shared"), pytest.param(False, 403, id="unshared")],
    )
    def test_follows_whether_a_grant_covers_the_folders_below(
        self,
        client: TestClient,
        db_session: Session,
        make_user,
        headers_for,
        inherited: bool,
        status: int,
    ) -> None:
        editor = make_user("editor")
        root = build_collection(db_session, "Root")
        inner = build_collection(db_session, "Inner", parent=root)
        grant_collection_role(
            db_session,
            editor,
            root,
            CollectionRole.EDIT,
            include_descendants=inherited,
        )
        models = [
            build_model(db_session, "Outer", collection=root),
            build_model(db_session, "Inner", collection=inner),
        ]

        response = client.post(
            DELETE,
            headers=headers_for(editor),
            json={"model_ids": [model.id for model in models]},
        )

        assert response.status_code == status, response.text

    def test_answers_with_the_first_refusal_in_the_order_asked(
        self, client: TestClient, db_session: Session, make_user, headers_for
    ) -> None:
        editor = make_user("editor")
        at_root = build_model(db_session, "At root")

        def refusal(*ids: int | None) -> tuple[int, str]:
            response = client.post(
                DELETE, headers=headers_for(editor), json={"model_ids": list(ids)}
            )
            return response.status_code, response.json()["detail"]

        assert refusal(at_root.id, 999_999) == (403, "root_collection_admin_required")
        assert refusal(999_999, at_root.id) == (404, "model_not_found")


class TestBatchTagLinks:
    def test_repeating_a_tag_adds_no_second_link(
        self, db_session: Session, edit, audited
    ) -> None:
        had, new = build_model(db_session, "Had"), build_model(db_session, "New")
        tag_model(db_session, had, build_tag(db_session, "Shared"))
        logged = len(_audited(db_session, "create", "model_tags"))

        answer = edit(TAGS, had, new, add=["shared", "SHARED "])

        assert answer["succeeded_count"] == 2
        links = db_session.exec(select(ModelTagLink.model_id)).all()
        assert sorted(links) == [had.id, new.id]
        added = _audited(db_session, "create", "model_tags")[logged:]
        assert [row["model_id"]["after"] for row in added] == [new.id]

    def test_a_tag_named_in_both_lists_ends_up_removed(
        self, db_session: Session, edit
    ) -> None:
        model = build_model(db_session)

        edit(TAGS, model, add=["Fleeting", "Kept"], remove=["fleeting"])

        names = db_session.exec(
            select(Tag.name).join(ModelTagLink, col(ModelTagLink.tag_id) == Tag.id)
        ).all()
        assert names == ["Kept"]

    def test_links_every_tag_past_one_write_block(
        self, db_session: Session, edit
    ) -> None:
        models = [build_model(db_session, f"Part {n}") for n in range(11)]
        tags = [f"Tag {n}" for n in range(100)]

        answer = edit(TAGS, *models, add=tags)

        linked = db_session.exec(select(ModelTagLink.model_id)).all()
        assert {id: linked.count(id) for id in set(linked)} == {
            model.id: 100 for model in models
        }
        assert {
            base["edit_version"] for base in answer["succeeded_versions"].values()
        } == {102}


@pytest.mark.usefixtures("audited")
class TestBatchAudit:
    def test_records_where_each_model_moved(self, db_session: Session, edit) -> None:
        source = build_collection(db_session, "Source")
        destination = build_collection(db_session, "Destination")
        moved = build_model(db_session, "Moved", collection=source)
        at_root = build_model(db_session, "At root")

        edit(MOVE, moved, at_root, collection="Destination")

        # The first request may also give the internal external-print Model its
        # Design Version; only the moved Models are under test.
        rows = [
            row
            for row in _audited(db_session, "update", "models")
            if row["id"] in {moved.id, at_root.id}
        ]
        assert {row["id"]: row["collection_id"] for row in rows} == {
            moved.id: {"before": source.id, "after": destination.id},
            at_root.id: {"before": None, "after": destination.id},
        }
        assert all(set(row) == {"id", "collection_id", "updated_at"} for row in rows)

    def test_records_one_trash_entry_for_each_model(
        self, client: TestClient, db_session: Session, auth_headers
    ) -> None:
        single, *several = [build_model(db_session, f"Part {n}") for n in range(3)]
        client.delete(f"/api/v1/models/{single.id}", headers=auth_headers)

        client.post(
            DELETE,
            headers=auth_headers,
            json={"model_ids": [model.id for model in several]},
        )

        rows = _audited(db_session, "soft_delete", "models")
        assert {row["id"] for row in rows} == {single.id, *(m.id for m in several)}
        assert len(rows) == 3
        assert len({frozenset(row) for row in rows}) == 1

    @pytest.mark.usefixtures("searchable")
    def test_asks_search_to_read_only_the_saved_models(
        self, db_session: Session, edit
    ) -> None:
        saved, stale = build_model(db_session, "Saved"), build_model(db_session)
        versions = {str(saved.id): _base(saved), str(stale.id): _base(stale)}
        versions[str(stale.id)]["edit_version"] = 5

        edit(TAGS, saved, stale, expected_versions=versions, add=["Tag"])

        requested = db_session.exec(select(SearchProjectionRequest.source_id)).all()
        assert requested == [saved.id]


class TestBatchTrash:
    def test_suppresses_the_linked_sources_of_every_model(
        self, client: TestClient, db_session: Session, auth_headers, linked, tmp_path
    ) -> None:
        keyed = linked("keyed.stl")
        by_path = linked(None, path=str(tmp_path / "sub" / "by-path.stl"))
        outside = linked(None, path="/elsewhere/outside.stl")
        local = build_model(db_session, "Local")
        build_file(db_session, local)
        linked("untouched.stl")

        client.post(
            DELETE,
            headers=auth_headers,
            json={"model_ids": [m.id for m in (keyed, by_path, outside, local)]},
        )

        assert set(_suppressed(db_session)) == {"keyed.stl", "sub/by-path.stl"}
        named = select(File.source_key).where(File.model_id == by_path.id)
        assert db_session.exec(named).one() == "sub/by-path.stl"

    def test_a_source_with_two_revisions_keeps_the_newest_checksum(
        self, client: TestClient, db_session: Session, auth_headers, linked, audited
    ) -> None:
        model = linked("part.stl", sha256="1" * 64)
        [first] = db_session.exec(select(File).where(File.model_id == model.id)).all()
        build_file(
            db_session,
            model,
            external=True,
            external_library_id=first.external_library_id,
            source_key="part.stl",
            sha256="2" * 64,
        )

        client.post(DELETE, headers=auth_headers, json={"model_ids": [model.id]})

        assert _suppressed(db_session) == {"part.stl": "2" * 64}
        [changed] = _audited(db_session, "update", "external_library_tombstones")
        assert changed["sha256"] == {"before": "1" * 64, "after": "2" * 64}

    def test_records_the_identity_of_each_suppressed_source(
        self, client: TestClient, db_session: Session, auth_headers, linked, audited
    ) -> None:
        ids = [linked(f"part-{n}.stl").id for n in range(2)]

        client.post(DELETE, headers=auth_headers, json={"model_ids": ids})

        assigned = db_session.exec(
            select(ExternalLibraryTombstone.source_key, ExternalLibraryTombstone.id)
        ).all()
        recorded = _audited(db_session, "create", "external_library_tombstones")
        assert {row["source_key"]["after"]: row["id"] for row in recorded} == {
            source_key: {"before": None, "after": identity}
            for source_key, identity in assigned
        }

    def test_leaves_the_multipart_members_named(
        self, client: TestClient, db_session: Session, auth_headers
    ) -> None:
        member, kept = build_model(db_session, "Member"), build_model(db_session)
        part = build_multipart_part(db_session, build_multipart_model(db_session))
        for order, model in enumerate((member, kept)):
            build_multipart_model_choice(db_session, part, model, sort_order=order)
        named = db_session.exec(select(MultipartModelChoice.model_id)).all()

        client.post(DELETE, headers=auth_headers, json={"model_ids": [member.id]})

        assert db_session.exec(select(MultipartModelChoice.model_id)).all() == named

    @pytest.mark.usefixtures("no_planner_statistics")
    def test_finds_linked_files_from_the_trashed_models(
        self, client: TestClient, db_session: Session, auth_headers, linked
    ) -> None:
        ids = [linked(f"part-{n}.stl").id for n in range(10)]

        with query_plans(db_session) as plans:
            client.post(DELETE, headers=auth_headers, json={"model_ids": ids})

        [files] = [plan for plan in plans if " files " in f"{plan} "]
        [tombstones] = [plan for plan in plans if "external_library_tombstones" in plan]
        assert files.startswith("SEARCH files") and "(model_id=?)" in files
        assert "(library_id=? AND source_key=?)" in tombstones


@pytest.mark.usefixtures("audited", "searchable")
class TestBatchCost:
    @pytest.fixture
    def statements(self, client: TestClient, auth_headers, sql_statements):
        def count(method: str, path: str, **request) -> int:
            with sql_statements.recording():
                response = client.request(method, path, headers=auth_headers, **request)
            assert response.status_code < 300, response.text
            return sql_statements.count

        return count

    @pytest.mark.parametrize(
        "path, changes",
        [
            *EDITS,
            pytest.param(TAGS, {"add": [], "remove": ["Old"]}, id="remove-tag"),
            pytest.param(DELETE, None, id="trash"),
        ],
    )
    def test_statement_count_does_not_grow_with_the_models(
        self, db_session: Session, statements, linked, path: str, changes: dict | None
    ) -> None:
        build_collection(db_session, "Destination")
        build_tag(db_session, "Batch tag")
        old = build_tag(db_session, "Old")
        folder = build_collection(db_session, "Source")
        models = [linked(f"part-{n}.stl", collection=folder) for n in range(72)]
        for model in models:
            tag_model(db_session, model, old)

        def cost(selected: list[Model]) -> int:
            payload = _payload(*selected)
            body = (
                {"model_ids": payload["model_ids"]}
                if changes is None
                else payload | changes
            )
            return statements("POST", path, json=body)

        cost(models[:1])
        few = cost(models[1:3])

        assert cost(models[3:]) == few

    @pytest.mark.parametrize("action", ["delete", "restore"])
    def test_folder_statement_count_does_not_grow_with_its_contents(
        self, db_session: Session, statements, linked, action: str
    ) -> None:
        def cost(name: str, size: int) -> int:
            root = build_collection(db_session, name)
            for n in range(size):
                inner = build_collection(db_session, f"{name} {n}", parent=root)
                linked(f"{name}-{n}.stl", collection=inner)
            path = f"/api/v1/collections/{root.id}"
            deleted = statements("DELETE", f"{path}?recursive=true")
            if action == "delete":
                return deleted
            return statements("POST", f"{path}/restore")

        cost("Warm", 1)
        few = cost("Few", 2)

        assert cost("Many", 40) == few
