"""Two people editing one Collection never overwrite each other silently.

A Collection's name, description, tags and cover are one editable record, as a
Model's or a Document's are. An editor sends back the version they started from,
and a write that started from an older one is refused with nothing changed. When
this goes red, the second person to save erases the first person's work and
neither of them is told.
"""

from __future__ import annotations

from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlmodel import Session, select

from app.db.models import CollectionRole, CollectionTagLink, LibraryRevision
from tests.factories import bearer, grant_collection_role

CONTRACT = {"X-PrintStash-Edit-Contract": "conditional-v1"}

WRITES = {
    "name": ("PATCH", "", {"name": "First"}, {"name": "Second"}),
    "description": ("PUT", "/readme", {"readme": "First"}, {"readme": "Second"}),
    "tags": ("PUT", "/tags", {"tags": ["first"]}, {"tags": ["second"]}),
}


@pytest.fixture(params=list(WRITES))
def write(request: pytest.FixtureRequest) -> tuple[str, str, dict, dict]:
    return WRITES[request.param]


@pytest.fixture
def epoch(db_session: Session) -> str:
    return db_session.exec(select(LibraryRevision.epoch)).one()


def _started_from(collection_id: int, epoch: str, version: int = 1) -> dict[str, str]:
    return {**CONTRACT, "If-Match": f'"collection-{collection_id}-e{epoch}-v{version}"'}


def _saved(client: TestClient, headers: dict[str, str], id: int) -> dict[str, Any]:
    """What anyone opening the Collection now sees."""
    found = client.get(f"/api/v1/collections/lookup?id={id}", headers=headers)
    readme = client.get(f"/api/v1/collections/{id}/readme", headers=headers)
    assert found.status_code == readme.status_code == 200
    collection = found.json()["collection"]
    return {
        "name": collection["name"],
        "tags": collection["tags"],
        "readme": readme.json()["readme"],
    }


class TestStaleWrite:
    def test_is_refused_with_nothing_changed(
        self, client, auth_headers, make_collection, epoch, write
    ) -> None:
        method, path, first, second = write
        collection = make_collection("Original")
        url = f"/api/v1/collections/{collection.id}{path}"
        headers = {**auth_headers, **_started_from(collection.id, epoch)}
        winner = client.request(method, url, json=first, headers=headers)
        assert winner.status_code == 200, winner.text
        saved = _saved(client, auth_headers, collection.id)

        loser = client.request(method, url, json=second, headers=headers)

        assert loser.status_code == 412, loser.text
        assert loser.json()["detail"] == "edit_conflict"
        assert _saved(client, auth_headers, collection.id) == saved

    def test_is_refused_after_a_client_without_preconditions(
        self, client, auth_headers, make_collection, epoch, write
    ) -> None:
        method, path, first, second = write
        collection = make_collection("Original")
        url = f"/api/v1/collections/{collection.id}{path}"
        older_client = client.request(method, url, json=first, headers=auth_headers)
        assert older_client.status_code == 200, older_client.text
        saved = _saved(client, auth_headers, collection.id)

        loser = client.request(
            method,
            url,
            json=second,
            headers={**auth_headers, **_started_from(collection.id, epoch)},
        )

        assert loser.status_code == 412, loser.text
        assert _saved(client, auth_headers, collection.id) == saved

    def test_is_refused_after_a_change_to_another_field(
        self, client, auth_headers, make_collection, epoch
    ) -> None:
        collection = make_collection("Original")
        renamed = client.patch(
            f"/api/v1/collections/{collection.id}",
            json={"name": "Renamed"},
            headers=auth_headers,
        )
        assert renamed.status_code == 200, renamed.text

        loser = client.put(
            f"/api/v1/collections/{collection.id}/readme",
            json={"readme": "About Original"},
            headers={**auth_headers, **_started_from(collection.id, epoch)},
        )

        assert loser.status_code == 412, loser.text
        assert _saved(client, auth_headers, collection.id)["readme"] is None

    def test_is_refused_after_a_restore_replaced_the_history(
        self, client, auth_headers, make_collection, write
    ) -> None:
        method, path, first, _second = write
        collection = make_collection("Original")

        response = client.request(
            method,
            f"/api/v1/collections/{collection.id}{path}",
            json=first,
            headers={**auth_headers, **_started_from(collection.id, "0" * 32)},
        )

        assert response.status_code == 412, response.text
        assert _saved(client, auth_headers, collection.id) == {
            "name": "Original",
            "tags": [],
            "readme": None,
        }

    def test_keeps_the_cover_someone_else_chose(
        self, client, auth_headers, make_collection, make_model, epoch
    ) -> None:
        collection = make_collection("Original")
        models = [make_model(n, collection=collection) for n in ("Bolt", "Nut")]
        covers = [{"kind": "models", "model_ids": [model.id]} for model in models]
        url = f"/api/v1/collections/{collection.id}/cover"
        headers = {**auth_headers, **_started_from(collection.id, epoch)}
        winner = client.put(url, json=covers[0], headers=headers)
        assert winner.status_code == 200, winner.text

        loser = client.put(url, json=covers[1], headers=headers)

        assert loser.status_code == 412, loser.text
        assert client.get(url, headers=auth_headers).json() == covers[0]


class TestCurrentWrite:
    def test_is_saved_with_the_version_to_edit_next(
        self, client, auth_headers, make_collection, epoch, write
    ) -> None:
        method, path, first, second = write
        collection = make_collection("Original")
        url = f"/api/v1/collections/{collection.id}{path}"
        saved = client.request(
            method,
            url,
            json=first,
            headers={**auth_headers, **_started_from(collection.id, epoch)},
        )
        assert saved.status_code == 200, saved.text
        receipt = saved.json()

        again = client.request(
            method,
            url,
            json=second,
            headers={
                **auth_headers,
                **_started_from(
                    collection.id, receipt["edit_epoch"], receipt["edit_version"]
                ),
            },
        )

        assert saved.headers["etag"] == (
            f'"collection-{collection.id}-e{epoch}-v{receipt["edit_version"]}"'
        )
        assert again.status_code == 200, again.text
        assert again.json()["edit_version"] > receipt["edit_version"]

    def test_starts_from_the_version_every_read_reports(
        self, client, auth_headers, make_collection, epoch
    ) -> None:
        collection = make_collection("Original")
        renamed = client.patch(
            f"/api/v1/collections/{collection.id}",
            json={"name": "Renamed"},
            headers=auth_headers,
        ).json()
        reads = {
            "/collections/children": lambda body: body["items"][0],
            f"/collections/lookup?id={collection.id}": lambda body: body["collection"],
            "/collections/search?q=ren": lambda body: body["items"][0],
            "/collections": lambda body: body[0],
            f"/collections/{collection.id}/readme": lambda body: body,
        }

        bases = {
            url: {
                key: pick(client.get(f"/api/v1{url}", headers=auth_headers).json())[key]
                for key in ("edit_epoch", "edit_version")
            }
            for url, pick in reads.items()
        }

        assert renamed["edit_version"] > 1
        assert bases == dict.fromkeys(
            reads, {"edit_epoch": epoch, "edit_version": renamed["edit_version"]}
        )

    def test_survives_a_rename_of_the_parent(
        self, client, auth_headers, make_collection, epoch
    ) -> None:
        parent = make_collection("Parent")
        child = make_collection("Child", parent=parent)
        renamed = client.patch(
            f"/api/v1/collections/{parent.id}",
            json={"name": "Renamed"},
            headers=auth_headers,
        )
        assert renamed.status_code == 200, renamed.text

        response = client.put(
            f"/api/v1/collections/{child.id}/readme",
            json={"readme": "About the child"},
            headers={**auth_headers, **_started_from(child.id, epoch)},
        )

        assert response.status_code == 200, response.text
        assert _saved(client, auth_headers, child.id)["readme"] == "About the child"

    def test_still_needs_the_role_for_that_field(
        self, client, db_session, make_collection, make_user, epoch
    ) -> None:
        collection = make_collection("Original")
        editor = make_user("editor")
        grant_collection_role(db_session, editor, collection.id, CollectionRole.EDIT)

        response = client.patch(
            f"/api/v1/collections/{collection.id}",
            json={"name": "Renamed"},
            headers={**bearer(editor), **_started_from(collection.id, epoch)},
        )

        assert response.status_code == 403, response.text
        assert _saved(client, bearer(editor), collection.id)["name"] == "Original"


class TestPreconditionHeaders:
    def test_are_required_by_the_contract_that_names_them(
        self, client, auth_headers, make_collection, write
    ) -> None:
        method, path, first, _second = write
        collection = make_collection("Original")

        response = client.request(
            method,
            f"/api/v1/collections/{collection.id}{path}",
            json=first,
            headers={**auth_headers, **CONTRACT},
        )

        assert response.status_code == 428, response.text
        assert response.json()["detail"] == "edit_precondition_required"

    def test_are_refused_under_an_unknown_contract(
        self, client, auth_headers, make_collection, write
    ) -> None:
        method, path, first, _second = write
        collection = make_collection("Original")

        response = client.request(
            method,
            f"/api/v1/collections/{collection.id}{path}",
            json=first,
            headers={**auth_headers, "X-PrintStash-Edit-Contract": "conditional-v2"},
        )

        assert response.status_code == 400, response.text
        assert response.json()["detail"] == "edit_contract_invalid"

    @pytest.mark.parametrize(
        "tag",
        ["*", "wrong", 'W/"collection-{id}-e{epoch}-v1"', '"model-{id}-e{epoch}-v1"'],
        ids=["wildcard", "malformed", "weak", "another-kind"],
    )
    def test_are_refused_when_they_do_not_name_this_collection(
        self, client, auth_headers, make_collection, epoch, tag
    ) -> None:
        collection = make_collection("Original")

        response = client.put(
            f"/api/v1/collections/{collection.id}/readme",
            json={"readme": "Lost"},
            headers={
                **auth_headers,
                "If-Match": tag.format(id=collection.id, epoch=epoch),
            },
        )

        assert response.status_code == 412, response.text
        assert _saved(client, auth_headers, collection.id)["readme"] is None


class TestEditVersion:
    @pytest.mark.parametrize(
        "change",
        [
            "UPDATE collections SET name='External' WHERE id=:id",
            "UPDATE collections SET readme='External' WHERE id=:id",
            "UPDATE collections SET parent_id=:other WHERE id=:id",
            'UPDATE collections SET cover_selection=\'{"kind": "models"}\' WHERE id=:id',
            "INSERT INTO collection_tags (collection_id, tag_id) VALUES (:id, :tag)",
            "DELETE FROM collection_tags WHERE tag_id=:held",
        ],
        ids=["name", "description", "parent", "cover", "tags", "tag-removed"],
    )
    def test_advances_for_a_writer_that_does_not_know_about_it(
        self, client, auth_headers, db_session, make_collection, make_tag, epoch, change
    ) -> None:
        collection, other = make_collection("Original"), make_collection("Other")
        tag, held = make_tag("external"), make_tag("held")
        db_session.add(CollectionTagLink(collection_id=collection.id, tag_id=held.id))
        db_session.commit()
        db_session.refresh(collection)
        started = collection.edit_version
        ids = {
            "id": collection.id,
            "other": other.id,
            "tag": tag.id,
            "held": held.id,
        }
        statement = text(change)
        db_session.execute(
            statement, {key: ids[key] for key in statement.compile().params}
        )
        db_session.commit()

        response = client.put(
            f"/api/v1/collections/{collection.id}/readme",
            json={"readme": "Written before the change"},
            headers={**auth_headers, **_started_from(collection.id, epoch, started)},
        )

        assert response.status_code == 412, response.text

    @pytest.mark.parametrize(
        ("method", "path", "payload"),
        [
            ("PATCH", "", {"name": "Original"}),
            ("PUT", "/readme", {"readme": "About"}),
            ("PUT", "/tags", {"tags": ["steel", "brass"]}),
            ("PUT", "/cover", {"kind": "automatic"}),
        ],
        ids=["name", "description", "tags", "cover"],
    )
    def test_stays_when_a_save_changes_nothing(
        self, client, auth_headers, make_collection, method, path, payload
    ) -> None:
        collection = make_collection("Original")
        url = f"/api/v1/collections/{collection.id}"
        for field, value in {
            "readme": {"readme": "About"},
            "tags": {"tags": ["brass", "steel"]},
        }.items():
            client.put(f"{url}/{field}", json=value, headers=auth_headers)
        before = client.get(f"{url}/readme", headers=auth_headers)

        saved = client.request(
            method,
            f"{url}{path}",
            json=payload,
            headers={
                **auth_headers,
                **CONTRACT,
                "If-Match": before.headers["etag"],
            },
        )

        assert saved.status_code == 200, saved.text
        assert saved.headers["etag"] == before.headers["etag"]
        after = client.get(f"{url}/readme", headers=auth_headers)
        assert after.headers["etag"] == before.headers["etag"]
        assert _saved(client, auth_headers, collection.id) == {
            "name": "Original",
            "tags": ["brass", "steel"],
            "readme": "About",
        }
