"""Who may add a tag to the library, or remove one from all of it.

A tag belongs to the Models, collections, files and multipart models of every
account. Removing one edits them all, so it needs EDIT wherever the tag is used,
in Trash as well; an account that can edit nothing adds none. The refusal never
says where the tag is used, nor how often.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import event
from sqlmodel import Session, select

from app.db.models import (
    Collection,
    CollectionRole,
    CollectionTagLink,
    FileTagLink,
    ModelTagLink,
    MultipartModelTagLink,
    Tag,
    User,
)
from tests._statements import StatementLog
from tests.factories.protocols import GrantRole, HeadersFor, MakeCollection, MakeUser

Use = Callable[..., None]


@pytest.fixture
def editor(
    make_user: MakeUser, make_collection: MakeCollection, grant_role: GrantRole
) -> User:
    """Someone who edits one collection and sees no other."""
    user = make_user("tag-editor")
    grant_role(user, make_collection("Shared"), CollectionRole.EDIT)
    return user


@pytest.fixture
def shared(db_session: Session, editor: User) -> Collection:
    return db_session.exec(select(Collection).where(Collection.name == "Shared")).one()


@pytest.fixture
def use(
    make_model,
    make_file,
    make_multipart_model,
    tag_model,
    tag_file,
    tag_collection,
    tag_multipart_model,
) -> Use:
    """Use a tag on one kind of row in a collection."""

    def apply(
        kind: str, tag: Tag, collection: Collection | None, *, trashed: bool = False
    ) -> None:
        match kind:
            case "model":
                tag_model(make_model(collection=collection, trashed=trashed), tag)
            case "file":
                tag_file(
                    make_file(make_model(collection=collection), trashed=trashed), tag
                )
            case "multipart":
                tag_multipart_model(
                    make_multipart_model(collection=collection, trashed=trashed), tag
                )
            case "collection":
                assert collection is not None
                tag_collection(collection, tag)

    return apply


KINDS = ["model", "file", "multipart", "collection"]


def _links(session: Session) -> list[int]:
    return [
        len(session.exec(select(link)).all())
        for link in (
            ModelTagLink,
            FileTagLink,
            MultipartModelTagLink,
            CollectionTagLink,
        )
    ]


class TestDeleteTag:
    @pytest.mark.parametrize("kind", KINDS)
    def test_is_refused_while_a_hidden_row_uses_it(
        self,
        client: TestClient,
        db_session: Session,
        editor: User,
        shared: Collection,
        make_collection: MakeCollection,
        make_tag: Any,
        headers_for: HeadersFor,
        use: Use,
        kind: str,
    ) -> None:
        tag = make_tag("Common")
        use(kind, tag, shared)
        use(kind, tag, make_collection("Hidden"))
        before = _links(db_session)

        response = client.delete(f"/api/v1/tags/{tag.id}", headers=headers_for(editor))

        assert response.status_code == 403, response.text
        assert response.json() == {"detail": "tag_delete_forbidden"}
        db_session.expire_all()
        assert _links(db_session) == before
        assert db_session.get_one(Tag, tag.id).deleted_at is None

    @pytest.mark.parametrize("kind", ["model", "file", "multipart"])
    def test_is_refused_while_a_hidden_row_in_trash_uses_it(
        self,
        client: TestClient,
        editor: User,
        make_collection: MakeCollection,
        make_tag: Any,
        headers_for: HeadersFor,
        use: Use,
        kind: str,
    ) -> None:
        tag = make_tag("Common")
        use(kind, tag, make_collection("Hidden"), trashed=True)

        response = client.delete(f"/api/v1/tags/{tag.id}", headers=headers_for(editor))

        assert response.status_code == 403, response.text

    def test_is_refused_while_a_hidden_collection_in_trash_uses_it(
        self,
        client: TestClient,
        editor: User,
        make_collection: MakeCollection,
        make_tag: Any,
        headers_for: HeadersFor,
        use: Use,
    ) -> None:
        tag = make_tag("Common")
        use("collection", tag, make_collection("Old", trashed=True))

        response = client.delete(f"/api/v1/tags/{tag.id}", headers=headers_for(editor))

        assert response.status_code == 403, response.text

    @pytest.mark.parametrize("kind", ["model", "file", "multipart"])
    def test_is_refused_while_a_row_outside_every_collection_uses_it(
        self,
        client: TestClient,
        editor: User,
        make_tag: Any,
        headers_for: HeadersFor,
        use: Use,
        kind: str,
    ) -> None:
        tag = make_tag("Common")
        use(kind, tag, None)

        response = client.delete(f"/api/v1/tags/{tag.id}", headers=headers_for(editor))

        assert response.status_code == 403, response.text

    def test_is_refused_with_view_on_the_place_that_uses_it(
        self,
        client: TestClient,
        editor: User,
        make_collection: MakeCollection,
        make_tag: Any,
        grant_role: GrantRole,
        headers_for: HeadersFor,
        use: Use,
    ) -> None:
        tag = make_tag("Common")
        readable = make_collection("Readable")
        grant_role(editor, readable, CollectionRole.VIEW)
        use("model", tag, readable)

        response = client.delete(f"/api/v1/tags/{tag.id}", headers=headers_for(editor))

        assert response.status_code == 403, response.text

    def test_is_refused_to_an_account_that_can_edit_nothing(
        self,
        client: TestClient,
        db_session: Session,
        make_user: MakeUser,
        make_tag: Any,
        headers_for: HeadersFor,
    ) -> None:
        tag = make_tag("Unused")

        response = client.delete(
            f"/api/v1/tags/{tag.id}", headers=headers_for(make_user("no-role"))
        )

        assert response.status_code == 403, response.text
        db_session.expire_all()
        assert db_session.get_one(Tag, tag.id).deleted_at is None

    @pytest.mark.parametrize("lost", ["administrator", "grant", "account"])
    def test_is_refused_when_authority_ends_before_the_write(
        self,
        client: TestClient,
        db_session: Session,
        make_user: MakeUser,
        make_tag,
        use: Use,
        shared: Collection,
        editor: User,
        headers_for: HeadersFor,
        lost: str,
    ) -> None:
        actor = make_user("admin", superuser=True) if lost != "grant" else editor
        tag = make_tag("Shared tag")
        use("model", tag, shared)
        before = _links(db_session)
        headers = headers_for(actor)
        change = {
            "administrator": "UPDATE users SET is_superuser = 0",
            "grant": "DELETE FROM collection_permissions",
            "account": "UPDATE users SET is_active = 0",
        }[lost]
        ended: list[str] = []

        def end_authority(_conn, cursor, statement, *_rest) -> None:
            if statement.startswith("BEGIN IMMEDIATE") and not ended:
                ended.append(change)
                cursor.execute(change)
                cursor.connection.commit()

        engine = db_session.get_bind()
        event.listen(engine, "before_cursor_execute", end_authority)
        try:
            response = client.delete(f"/api/v1/tags/{tag.id}", headers=headers)
        finally:
            event.remove(engine, "before_cursor_execute", end_authority)

        assert ended
        assert response.status_code == 403, response.text
        assert _links(db_session) == before

    def test_an_editor_of_every_place_removes_it_from_all_of_them(
        self,
        client: TestClient,
        db_session: Session,
        editor: User,
        shared: Collection,
        make_collection: MakeCollection,
        make_tag: Any,
        grant_role: GrantRole,
        headers_for: HeadersFor,
        use: Use,
    ) -> None:
        tag = make_tag("Mine")
        old = make_collection("Old", trashed=True)
        grant_role(editor, old, CollectionRole.EDIT)
        nested = make_collection("Nested", parent=shared)
        for kind in KINDS:
            use(kind, tag, nested)
        use("model", tag, shared, trashed=True)
        use("collection", tag, old)
        use("model", tag, old, trashed=True)

        response = client.delete(f"/api/v1/tags/{tag.id}", headers=headers_for(editor))

        assert response.status_code == 204, response.text
        db_session.expire_all()
        assert _links(db_session) == [0, 0, 0, 0]
        assert db_session.get_one(Tag, tag.id).deleted_at is not None

    def test_checking_costs_the_same_however_many_places_use_it(
        self,
        client: TestClient,
        editor: User,
        shared: Collection,
        make_collection: MakeCollection,
        make_tag: Any,
        headers_for: HeadersFor,
        use: Use,
        sql_statements: StatementLog,
    ) -> None:
        headers = headers_for(editor)
        hidden = make_collection("Hidden")
        costs = []
        for size in (1, 12):
            tag = make_tag(f"Size {size}")
            for number in range(size):
                folder = make_collection(f"Folder {size} {number}", parent=shared)
                for kind in KINDS:
                    use(kind, tag, folder)
            use("model", tag, hidden)
            with sql_statements.recording():
                response = client.delete(f"/api/v1/tags/{tag.id}", headers=headers)
            assert response.status_code == 403, response.text
            costs.append((sql_statements.count, sql_statements.max_bound_parameters))

        assert costs[0] == costs[1]


class TestCreateTag:
    @pytest.mark.parametrize("role", [None, CollectionRole.VIEW], ids=["none", "view"])
    def test_is_refused_to_an_account_that_can_edit_nothing(
        self,
        client: TestClient,
        db_session: Session,
        make_user: MakeUser,
        make_collection: MakeCollection,
        grant_role: GrantRole,
        headers_for: HeadersFor,
        role: CollectionRole | None,
    ) -> None:
        user = make_user("reader")
        if role is not None:
            grant_role(user, make_collection("Readable"), role)

        response = client.post(
            "/api/v1/tags", json={"name": "New"}, headers=headers_for(user)
        )

        assert response.status_code == 403, response.text
        assert response.json() == {"detail": "tag_create_forbidden"}
        assert db_session.exec(select(Tag)).all() == []

    def test_an_editor_of_one_collection_adds_it(
        self, client: TestClient, editor: User, headers_for: HeadersFor
    ) -> None:
        response = client.post(
            "/api/v1/tags", json={"name": "New"}, headers=headers_for(editor)
        )

        assert response.status_code == 201, response.text
        assert response.json()["name"] == "New"
