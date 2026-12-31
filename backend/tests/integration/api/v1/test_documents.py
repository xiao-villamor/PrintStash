"""Documents: the notes, manuals and images that live beside a model.

A document is either editable markdown kept in the database or an uploaded blob kept in
storage, and the two rules that matter cut across both. **Nothing is overwritten**: a
blob whose destination key is already occupied is a 409 and the existing bytes are left
exactly as they were, because that key may hold somebody else's file. And **a failed
write leaves nothing behind**: if the row cannot be committed, the blob it staged is
rolled back rather than orphaned where only the vault audit would ever find it.

Reads and writes are governed by the document's collection role — VIEW can read, EDIT
can change, and only a superuser can purge a trashed document for good.
"""

from __future__ import annotations

import asyncio
import hashlib
import io
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import printstash_core.time
import pytest
from fastapi import HTTPException, UploadFile
from fastapi.testclient import TestClient
from sqlmodel import Session, select

from app.api.command_actor import CommandActor
from app.api.v1 import documents as documents_router
from app.core.config import _overlay
from app.core.errors import ErrorKind, OperationError
from app.db.models import CollectionRole, Document, User
from app.modules.library import document_uploads, taxonomy
from app.modules.storage.storage_backend.runtime import get_backend
from tests._env import use_local_storage
from tests.factories import (
    bearer,
    build_collection,
    build_document,
    build_model,
    build_multipart_model,
    build_user,
    grant_collection_role,
    store_owned_bytes,
)

_PNG = bytes.fromhex(
    "89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c4"
    "890000000a49444154789c6360000002000154a24f6f0000000049454e44ae426082"
)

PDF_BYTES = b"%PDF-1.4 hi"


@pytest.fixture(autouse=True)
def document_storage(tmp_path: Path) -> Path:
    """Every document write touches storage; keep it inside the test's tmp dir."""
    return use_local_storage(tmp_path)


def _grant(
    session: Session, user: User, collection_id: int, role: CollectionRole
) -> None:
    grant_collection_role(session, user, collection_id, role)


MEGABYTE = 1024 * 1024
_OVER_A_MEGABYTE = b"%PDF" + b"x" * (2 * MEGABYTE)


@pytest.fixture
def tiny_upload_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    """A 1 MB upload cap, so the size guards can be tripped without 512 MB of bytes."""
    monkeypatch.setitem(_overlay, "max_upload_mb", 1)


@pytest.fixture
def admin(db_session: Session) -> User:
    return build_user(db_session, "doc-admin", superuser=True)


@pytest.fixture
def admin_headers(admin: User) -> dict[str, str]:
    return bearer(admin)


@pytest.fixture
def markdown_doc(client: TestClient, admin_headers: dict[str, str]):
    def build(name: str = "Doc", **body: Any) -> dict:
        payload: dict[str, Any] = {"name": name, "collection_id": None, "body": "x"}
        payload.update(body)
        response = client.post("/api/v1/documents", json=payload, headers=admin_headers)
        assert response.status_code == 201, response.text
        return response.json()

    return build


@pytest.fixture
def uploaded_pdf(client: TestClient, admin_headers: dict[str, str]):
    def build(filename: str = "manual.pdf", content: bytes = PDF_BYTES) -> dict:
        response = client.post(
            "/api/v1/documents/upload",
            files={"file": (filename, content, "application/pdf")},
            headers=admin_headers,
        )
        assert response.status_code == 201, response.text
        return response.json()

    return build


class TestListDocuments:
    def test_lists_a_collections_documents(
        self, client: TestClient, db_session: Session, admin_headers: dict[str, str]
    ) -> None:
        collection = taxonomy.resolve_or_create_collection(db_session, "Guides")
        created = client.post(
            "/api/v1/documents",
            json={"name": "Assembly", "collection_id": collection.id, "body": "# Step"},
            headers=admin_headers,
        ).json()

        listed = client.get(
            f"/api/v1/documents?collection={collection.path}", headers=admin_headers
        ).json()

        assert [row["id"] for row in listed] == [created["id"]]

    def test_excludes_nested_collections_when_direct_is_set(
        self, client: TestClient, db_session: Session, admin_headers: dict[str, str]
    ) -> None:
        parent = taxonomy.resolve_or_create_collection(db_session, "Parent")
        child = taxonomy.resolve_or_create_collection(db_session, "Parent/Child")
        direct = client.post(
            "/api/v1/documents",
            json={"name": "Direct", "collection_id": parent.id, "body": "x"},
            headers=admin_headers,
        ).json()
        client.post(
            "/api/v1/documents",
            json={"name": "Nested", "collection_id": child.id, "body": "x"},
            headers=admin_headers,
        )

        listed = client.get(
            f"/api/v1/documents?collection={parent.path}&direct=true",
            headers=admin_headers,
        ).json()

        assert [row["id"] for row in listed] == [direct["id"]]

    def test_lists_root_documents_when_direct_is_set_without_a_collection(
        self, client: TestClient, admin_headers: dict[str, str], markdown_doc
    ) -> None:
        root = markdown_doc("Root doc")

        listed = client.get(
            "/api/v1/documents?direct=true", headers=admin_headers
        ).json()

        assert root["id"] in [row["id"] for row in listed]

    def test_filters_by_name(
        self, client: TestClient, admin_headers: dict[str, str], markdown_doc
    ) -> None:
        markdown_doc("Assembly Guide")
        markdown_doc("Unrelated")

        listed = client.get(
            "/api/v1/documents?q=assembly", headers=admin_headers
        ).json()

        assert [row["name"] for row in listed] == ["Assembly Guide"]

    @pytest.mark.parametrize(
        ("query", "expected"),
        [("инструкция", ["Инструкция 50%"]), ("50%", ["Инструкция 50%"]), ("И%я", [])],
        ids=["any-case", "literal-percent", "no-wildcard"],
    )
    def test_filters_names_outside_ascii(
        self,
        client: TestClient,
        admin_headers: dict[str, str],
        markdown_doc,
        query: str,
        expected: list[str],
    ) -> None:
        markdown_doc("Инструкция 50%")
        markdown_doc("Чертёж 500")

        listed = client.get(
            "/api/v1/documents", params={"q": query}, headers=admin_headers
        )

        assert [row["name"] for row in listed.json()] == expected

    def test_filters_by_the_words_inside_a_guide(
        self, client: TestClient, admin_headers: dict[str, str], markdown_doc
    ) -> None:
        guide = markdown_doc("Nozzle", body="Usa la Espátula fina")
        markdown_doc("Bed", body="Agua y jabón")

        listed = client.get(
            "/api/v1/documents", params={"q": "espatula"}, headers=admin_headers
        )

        assert [row["id"] for row in listed.json()] == [guide["id"]]

    def test_shows_a_user_only_the_collections_they_can_reach(
        self, client: TestClient, db_session: Session, admin_headers: dict[str, str]
    ) -> None:
        theirs = taxonomy.resolve_or_create_collection(db_session, "Theirs")
        mine = taxonomy.resolve_or_create_collection(db_session, "Mine")
        member = build_user(db_session, "partial-access")
        _grant(db_session, member, mine.id, CollectionRole.VIEW)
        visible = client.post(
            "/api/v1/documents",
            json={"name": "Visible", "collection_id": mine.id, "body": "x"},
            headers=admin_headers,
        ).json()
        client.post(
            "/api/v1/documents",
            json={"name": "Hidden", "collection_id": theirs.id, "body": "x"},
            headers=admin_headers,
        )

        listed = client.get("/api/v1/documents", headers=bearer(member)).json()

        assert [row["id"] for row in listed] == [visible["id"]]

    def test_returns_nothing_to_a_user_with_no_collection_access(
        self, client: TestClient, db_session: Session
    ) -> None:
        outsider = build_user(db_session, "no-access")

        listed = client.get("/api/v1/documents", headers=bearer(outsider)).json()

        assert listed == []

    def test_rejects_an_unauthenticated_caller(self, client: TestClient) -> None:
        assert client.get("/api/v1/documents").status_code == 401


class TestItemForScope:
    def test_refuses_a_document_without_a_stored_id(self, db_session: Session) -> None:
        doc = build_document(db_session)
        db_session.expunge(doc)
        doc.id = None

        with pytest.raises(RuntimeError, match="Document has no stored id"):
            documents_router._item_for_scope(doc, None, None, CollectionRole.ADMIN)

    def test_converts_an_explicit_offset_to_utc(self, db_session: Session) -> None:
        doc = build_document(db_session)
        doc.updated_at = datetime.fromisoformat("2026-03-01T14:00:00.123456+02:00")

        item = documents_router._item_for_scope(doc, None, None, CollectionRole.ADMIN)

        assert item.updated_at.utcoffset() == timedelta(0)
        assert item.updated_at == datetime(2026, 3, 1, 12, 0, 0, 123456, UTC)


_VALID_NAMES = [
    pytest.param("x", id="min"),
    pytest.param("New Name", id="internal-space"),
    pytest.param(" " + "x" * 253 + " ", id="max"),
]
_INVALID_NAMES = [
    pytest.param("", id="empty"),
    pytest.param("   ", id="spaces"),
    pytest.param("\t", id="tab"),
    pytest.param("\u00a0\u2003", id="unicode-space"),
    pytest.param("x" * 255 + " ", id="over-limit-before-trimming"),
]


class TestCreateDocument:
    @pytest.mark.parametrize("name", _INVALID_NAMES)
    def test_rejects_invalid_name_without_creating_a_document(
        self,
        client: TestClient,
        db_session: Session,
        admin_headers: dict[str, str],
        name: str,
    ) -> None:
        response = client.post(
            "/api/v1/documents",
            json={"name": name, "body": "draft"},
            headers=admin_headers,
        )

        assert response.status_code == 422, response.text
        assert db_session.exec(select(Document)).all() == []

    @pytest.mark.parametrize("name", _VALID_NAMES)
    def test_accepts_name_at_length_limit(self, markdown_doc, name: str) -> None:
        assert markdown_doc(name)["name"] == name.strip()

    def test_preserves_the_utc_instant_on_readback(
        self,
        client: TestClient,
        admin_headers: dict[str, str],
        markdown_doc,
        monkeypatch,
    ) -> None:
        instant = datetime(2026, 3, 1, 12, 0, 0, 123456, UTC)

        class FixedClock:
            @staticmethod
            def now(tz):
                return instant.astimezone(tz)

        monkeypatch.setattr(printstash_core.time, "datetime", FixedClock)

        created = markdown_doc()
        response = client.get("/api/v1/documents", headers=admin_headers)

        assert response.status_code == 200, response.text
        [listed] = response.json()
        assert listed["id"] == created["id"]
        timestamps = [created["updated_at"], listed["updated_at"]]
        parsed = [datetime.fromisoformat(value) for value in timestamps]
        assert parsed == [instant, instant]
        assert [value.utcoffset() for value in parsed] == [timedelta(0), timedelta(0)]

    def test_returns_the_created_markdown_document(
        self, client: TestClient, db_session: Session, admin_headers: dict[str, str]
    ) -> None:
        collection = taxonomy.resolve_or_create_collection(db_session, "Guides")

        response = client.post(
            "/api/v1/documents",
            json={"name": "Assembly", "collection_id": collection.id, "body": "# Step"},
            headers=admin_headers,
        )

        assert response.status_code == 201, response.text
        assert response.json()["kind"] == "markdown"

    def test_inherits_model_permissions_for_markdown(
        self,
        client: TestClient,
        db_session: Session,
        admin_headers: dict[str, str],
        make_model,
    ) -> None:
        collection = taxonomy.resolve_or_create_collection(
            db_session, "Attached guides"
        )
        model = make_model(collection=collection)
        viewer = build_user(db_session, "attached-guide-viewer")
        _grant(db_session, viewer, collection.id, CollectionRole.VIEW)
        payload = {"name": "Assembly", "model_id": model.id, "body": "# Step"}

        denied = client.post("/api/v1/documents", json=payload, headers=bearer(viewer))
        assert denied.status_code == 403
        conflicting = client.post(
            "/api/v1/documents",
            json=payload | {"collection_id": collection.id},
            headers=admin_headers,
        )
        assert conflicting.status_code == 400

        response = client.post("/api/v1/documents", json=payload, headers=admin_headers)
        assert response.status_code == 201, response.text
        doc = response.json()
        assert doc["model_id"] == model.id
        assert doc["body"] == "# Step"
        listed = client.get(
            f"/api/v1/documents?model_id={model.id}", headers=bearer(viewer)
        )
        assert [item["id"] for item in listed.json()] == [doc["id"]]

    def test_reports_an_unknown_collection_as_not_found(
        self, client: TestClient, admin_headers: dict[str, str]
    ) -> None:
        response = client.post(
            "/api/v1/documents",
            json={"name": "Ghost", "collection_id": 999999, "body": "x"},
            headers=admin_headers,
        )

        assert response.status_code == 404, response.text
        assert response.json()["detail"] == "collection_not_found"

    def test_reports_a_trashed_collection_as_not_found(
        self, client: TestClient, db_session: Session, admin_headers: dict[str, str]
    ) -> None:
        collection = build_collection(db_session, "Discarded", trashed=True)

        response = client.post(
            "/api/v1/documents",
            json={"name": "Guide", "collection_id": collection.id, "body": "x"},
            headers=admin_headers,
        )

        assert response.status_code == 404, response.text
        assert response.json()["detail"] == "collection_not_found"
        assert db_session.exec(select(Document)).all() == []

    def test_requires_edit_on_the_collection(
        self, client: TestClient, db_session: Session
    ) -> None:
        collection = taxonomy.resolve_or_create_collection(db_session, "Locked")
        viewer = build_user(db_session, "doc-viewer")
        _grant(db_session, viewer, collection.id, CollectionRole.VIEW)

        response = client.post(
            "/api/v1/documents",
            json={"name": "Nope", "collection_id": collection.id, "body": ""},
            headers=bearer(viewer),
        )

        assert response.status_code == 403, response.text


class TestRepeatedCreateRequest:
    """A client that lost the answer asks again under the same Idempotency-Key."""

    KEY = {"Idempotency-Key": "0a" * 16}
    PAYLOAD = {"name": "Guide", "collection_id": None, "body": "Oil the parts"}

    def test_replays_the_historical_fingerprint_for_a_padded_name(
        self, client: TestClient, db_session: Session, admin_headers: dict[str, str]
    ) -> None:
        headers = admin_headers | self.KEY
        payload = self.PAYLOAD | {"name": "  Guide  "}
        historical_json = (
            b'{"name":"  Guide  ","collection_id":null,"multipart_model_id":null,'
            b'"model_id":null,"body":"Oil the parts"}'
        )
        first = client.post("/api/v1/documents", json=payload, headers=headers)
        assert first.status_code == 201, first.text
        assert first.json()["name"] == "Guide"
        doc = db_session.get_one(Document, first.json()["id"])
        assert (
            doc.create_request_fingerprint
            == hashlib.sha256(historical_json).hexdigest()
        )

        repeated = client.post("/api/v1/documents", json=payload, headers=headers)
        assert repeated.status_code == 201, repeated.text
        assert repeated.json() == first.json()

        trimmed = client.post("/api/v1/documents", json=self.PAYLOAD, headers=headers)
        assert trimmed.status_code == 409, trimmed.text
        assert trimmed.json()["detail"] == "document_request_conflict"
        assert len(db_session.exec(select(Document)).all()) == 1

    def test_returns_the_document_it_already_created(
        self, client: TestClient, db_session: Session, admin_headers: dict[str, str]
    ) -> None:
        headers = admin_headers | self.KEY

        first = client.post("/api/v1/documents", json=self.PAYLOAD, headers=headers)
        repeated = client.post("/api/v1/documents", json=self.PAYLOAD, headers=headers)

        assert first.status_code == repeated.status_code == 201, repeated.text
        assert repeated.json() == first.json()
        assert len(db_session.exec(select(Document)).all()) == 1

    def test_returns_what_a_colleague_has_written_since(
        self, client: TestClient, admin_headers: dict[str, str]
    ) -> None:
        headers = admin_headers | self.KEY
        first = client.post("/api/v1/documents", json=self.PAYLOAD, headers=headers)
        client.put(
            f"/api/v1/documents/{first.json()['id']}",
            json={"body": "Oil and glue"},
            headers=admin_headers,
        )

        repeated = client.post("/api/v1/documents", json=self.PAYLOAD, headers=headers)

        assert repeated.status_code == 201, repeated.text
        assert repeated.json()["id"] == first.json()["id"]
        assert repeated.json()["body"] == "Oil and glue"

    @pytest.mark.parametrize(
        "headers",
        [
            pytest.param([{}, {}], id="no-key"),
            pytest.param([KEY, {"Idempotency-Key": "0b" * 16}], id="another-key"),
        ],
    )
    def test_creates_another_document_for_another_request(
        self,
        client: TestClient,
        db_session: Session,
        admin_headers: dict[str, str],
        headers: list[dict[str, str]],
    ) -> None:
        for extra in headers:
            response = client.post(
                "/api/v1/documents", json=self.PAYLOAD, headers=admin_headers | extra
            )
            assert response.status_code == 201, response.text

        assert len(db_session.exec(select(Document)).all()) == 2

    def test_keeps_the_requests_of_two_people_apart(
        self, client: TestClient, db_session: Session, admin_headers: dict[str, str]
    ) -> None:
        other = build_user(db_session, "second-admin", superuser=True)
        first = client.post(
            "/api/v1/documents", json=self.PAYLOAD, headers=admin_headers | self.KEY
        )

        second = client.post(
            "/api/v1/documents", json=self.PAYLOAD, headers=bearer(other) | self.KEY
        )

        assert second.status_code == 201, second.text
        assert second.json()["id"] != first.json()["id"]

    def test_refuses_other_content_under_a_used_key(
        self, client: TestClient, db_session: Session, admin_headers: dict[str, str]
    ) -> None:
        headers = admin_headers | self.KEY
        client.post("/api/v1/documents", json=self.PAYLOAD, headers=headers)

        changed = client.post(
            "/api/v1/documents", json=self.PAYLOAD | {"body": "New"}, headers=headers
        )

        assert changed.status_code == 409, changed.text
        assert changed.json()["detail"] == "document_request_conflict"
        assert len(db_session.exec(select(Document)).all()) == 1

    def test_does_not_return_a_document_that_is_in_the_trash(
        self, client: TestClient, admin_headers: dict[str, str]
    ) -> None:
        headers = admin_headers | self.KEY
        first = client.post("/api/v1/documents", json=self.PAYLOAD, headers=headers)
        client.delete(f"/api/v1/documents/{first.json()['id']}", headers=admin_headers)

        repeated = client.post("/api/v1/documents", json=self.PAYLOAD, headers=headers)

        assert repeated.status_code == 409, repeated.text
        assert repeated.json()["detail"] == "document_request_conflict"

    def test_requires_edit_where_the_document_is_now(
        self, client: TestClient, db_session: Session
    ) -> None:
        reachable = build_collection(db_session, "Reachable")
        locked = build_collection(db_session, "Locked away")
        author = build_user(db_session, "guide-author")
        _grant(db_session, author, reachable.id, CollectionRole.EDIT)
        headers = bearer(author) | self.KEY
        payload = self.PAYLOAD | {"collection_id": reachable.id}
        first = client.post("/api/v1/documents", json=payload, headers=headers)
        document = db_session.get_one(Document, first.json()["id"])
        document.collection_id = locked.id
        db_session.add(document)
        db_session.commit()

        repeated = client.post("/api/v1/documents", json=payload, headers=headers)

        assert repeated.status_code == 403, repeated.text

    def test_rejects_a_key_that_is_no_identifier(
        self, client: TestClient, db_session: Session, admin_headers: dict[str, str]
    ) -> None:
        response = client.post(
            "/api/v1/documents",
            json=self.PAYLOAD,
            headers=admin_headers | {"Idempotency-Key": "again"},
        )

        assert response.status_code == 422, response.text
        assert db_session.exec(select(Document)).all() == []


class TestUploadDocument:
    def test_rejects_blank_binary_document_name(
        self, client: TestClient, db_session: Session, admin_headers: dict[str, str]
    ) -> None:
        response = client.post(
            "/api/v1/documents/upload",
            data={"name": " \t\u2003"},
            files={"file": ("manual.pdf", PDF_BYTES, "application/pdf")},
            headers=admin_headers,
        )

        assert response.status_code == 400, response.text
        assert response.json()["detail"] == "document_name_invalid"
        assert db_session.exec(select(Document)).all() == []

    def test_linked_guide_inherits_its_multipart_models_collection(
        self, client: TestClient, db_session: Session, admin_headers: dict[str, str]
    ) -> None:
        collection = taxonomy.resolve_or_create_collection(db_session, "Projects")
        aggregate = build_multipart_model(db_session, "Lamp", collection=collection)

        response = client.post(
            "/api/v1/documents/upload",
            data={"multipart_model_id": str(aggregate.id)},
            files={"file": ("assembly.md", b"# Assembly", "text/markdown")},
            headers=admin_headers,
        )

        assert response.status_code == 201, response.text
        assert response.json()["collection_id"] == collection.id
        assert response.json()["multipart_model_id"] == aggregate.id
        detail = client.get(
            f"/api/v1/multipart-models/{aggregate.id}", headers=admin_headers
        ).json()
        assert detail["guide_count"] == 1
        assert [guide["name"] for guide in detail["guides"]] == ["assembly"]

    def test_requires_edit_access_to_add_a_multipart_guide(
        self, client: TestClient, db_session: Session
    ) -> None:
        collection = taxonomy.resolve_or_create_collection(db_session, "Shared")
        aggregate = build_multipart_model(db_session, "Lamp", collection=collection)
        viewer = build_user(db_session, "guide-viewer")
        _grant(db_session, viewer, collection.id, CollectionRole.VIEW)

        response = client.post(
            "/api/v1/documents/upload",
            data={"multipart_model_id": str(aggregate.id)},
            files={"file": ("assembly.pdf", PDF_BYTES, "application/pdf")},
            headers=bearer(viewer),
        )

        assert response.status_code == 403

    def test_rejects_a_collection_that_differs_from_the_multipart_model(
        self, client: TestClient, db_session: Session, admin_headers: dict[str, str]
    ) -> None:
        project = taxonomy.resolve_or_create_collection(db_session, "Project")
        other = taxonomy.resolve_or_create_collection(db_session, "Other")
        aggregate = build_multipart_model(db_session, "Lamp", collection=project)

        response = client.post(
            "/api/v1/documents/upload",
            data={
                "multipart_model_id": str(aggregate.id),
                "collection_id": str(other.id),
            },
            files={"file": ("assembly.pdf", PDF_BYTES, "application/pdf")},
            headers=admin_headers,
        )

        assert response.status_code == 400
        assert response.json()["detail"] == "multipart_guide_collection_mismatch"

    def test_returns_the_uploaded_document(
        self, client: TestClient, uploaded_pdf
    ) -> None:
        uploaded = uploaded_pdf()

        assert uploaded["kind"] == "pdf"
        assert uploaded["filename"]

    def test_tells_a_client_its_file_is_too_big_rather_than_its_request(
        self,
        client: TestClient,
        admin_headers: dict[str, str],
        tiny_upload_limit,
    ) -> None:
        """The per-file cap is what the user is subject to, so it is what they hear.

        The app-wide body ceiling sits above this cap on purpose. With one number
        for both it fired first and every client saw `request_too_large` — which
        reads as "your request is malformed" for a file that is merely large, and
        offers nothing to act on.
        """
        response = client.post(
            "/api/v1/documents/upload",
            files={
                "file": (
                    "manual.pdf",
                    b"%PDF" + b"x" * (2 * MEGABYTE),
                    "application/pdf",
                )
            },
            headers=admin_headers,
        )

        assert response.status_code == 413, response.text
        assert response.json()["detail"] == "upload_too_large"

    def test_names_the_document_after_the_filename_when_none_is_given(
        self, client: TestClient, admin_headers: dict[str, str]
    ) -> None:
        response = client.post(
            "/api/v1/documents/upload",
            files={"file": ("notes.md", b"# hi", "text/markdown")},
            headers=admin_headers,
        )

        assert response.status_code == 201, response.text
        assert response.json()["name"] == "notes"

    def test_keeps_a_markdown_upload_editable(
        self, client: TestClient, admin_headers: dict[str, str]
    ) -> None:
        response = client.post(
            "/api/v1/documents/upload",
            files={"file": ("notes.md", b"# hi", "text/markdown")},
            headers=admin_headers,
        )

        assert response.json()["kind"] == "markdown"

    def test_classifies_an_unknown_extension_as_other(
        self, client: TestClient, admin_headers: dict[str, str]
    ) -> None:
        response = client.post(
            "/api/v1/documents/upload",
            files={"file": ("archive.zip", b"PK\x03\x04", "application/zip")},
            headers=admin_headers,
        )

        assert response.status_code == 201, response.text
        assert response.json()["kind"] == "other"

    @pytest.mark.asyncio
    async def test_rejects_a_part_that_declares_more_than_the_upload_limit(
        self, db_session: Session, admin: User, tiny_upload_limit
    ) -> None:
        # Called directly because these three cover the three *sizes* this endpoint
        # bounds — the declared part size, the decoded markdown body, and the
        # stored blob — and only the first is reachable through a client. The row
        # below proves the HTTP path reaches this guard rather than the app-wide
        # body ceiling swallowing it.
        oversized = UploadFile(
            filename="manual.pdf", file=io.BytesIO(_OVER_A_MEGABYTE), size=2 * MEGABYTE
        )

        with pytest.raises(OperationError) as raised:
            await documents_router.upload_document(
                file=oversized,
                name=None,
                collection_id=None,
                multipart_model_id=None,
                actor=CommandActor.from_user(admin),
            )

        assert raised.value.kind is ErrorKind.TOO_LARGE
        assert raised.value.detail == "upload_too_large"

    @pytest.mark.asyncio
    async def test_rejects_markdown_longer_than_the_upload_limit(
        self, db_session: Session, admin: User, tiny_upload_limit
    ) -> None:
        # A markdown document's body is stored in the row rather than as a blob,
        # so its length is bounded after the read rather than before it.
        oversized = UploadFile(
            filename="notes.md", file=io.BytesIO(_OVER_A_MEGABYTE), size=None
        )

        with pytest.raises(OperationError) as raised:
            await documents_router.upload_document(
                file=oversized,
                name=None,
                collection_id=None,
                multipart_model_id=None,
                actor=CommandActor.from_user(admin),
            )

        assert raised.value.kind is ErrorKind.TOO_LARGE
        assert raised.value.detail == "upload_too_large"

    @pytest.mark.asyncio
    async def test_rejects_a_blob_that_stored_more_than_the_upload_limit(
        self, db_session: Session, admin: User, tiny_upload_limit
    ) -> None:
        # The binary path streams to storage first, so the authoritative size is
        # the one the receipt reports — a stream that turned out larger than it
        # declared is caught here and rolled back rather than kept.
        oversized = UploadFile(
            filename="manual.pdf", file=io.BytesIO(_OVER_A_MEGABYTE), size=None
        )

        with pytest.raises(OperationError) as raised:
            await documents_router.upload_document(
                file=oversized,
                name=None,
                collection_id=None,
                multipart_model_id=None,
                actor=CommandActor.from_user(admin),
            )

        assert raised.value.kind is ErrorKind.TOO_LARGE
        assert raised.value.detail == "upload_too_large"

    def test_refuses_to_overwrite_an_occupied_destination(
        self, client: TestClient, admin_headers: dict[str, str]
    ) -> None:
        occupied = Path(get_backend().document_file_key(1, "manual.pdf"))
        occupied.parent.mkdir(parents=True, exist_ok=True)
        occupied.write_bytes(b"pre-existing user data")

        response = client.post(
            "/api/v1/documents/upload",
            files={"file": ("manual.pdf", b"%PDF incoming", "application/pdf")},
            headers=admin_headers,
        )

        assert response.status_code == 409, response.text
        assert response.json()["detail"] == "storage_destination_exists"

    def test_leaves_the_occupied_bytes_alone(
        self, client: TestClient, admin_headers: dict[str, str]
    ) -> None:
        occupied = Path(get_backend().document_file_key(1, "manual.pdf"))
        occupied.parent.mkdir(parents=True, exist_ok=True)
        occupied.write_bytes(b"pre-existing user data")

        client.post(
            "/api/v1/documents/upload",
            files={"file": ("manual.pdf", b"%PDF incoming", "application/pdf")},
            headers=admin_headers,
        )

        assert occupied.read_bytes() == b"pre-existing user data"

    def test_creates_no_row_when_the_destination_is_occupied(
        self, client: TestClient, db_session: Session, admin_headers: dict[str, str]
    ) -> None:
        occupied = Path(get_backend().document_file_key(1, "manual.pdf"))
        occupied.parent.mkdir(parents=True, exist_ok=True)
        occupied.write_bytes(b"pre-existing user data")

        client.post(
            "/api/v1/documents/upload",
            files={"file": ("manual.pdf", b"%PDF incoming", "application/pdf")},
            headers=admin_headers,
        )

        assert db_session.exec(select(Document)).all() == []

    def test_rolls_back_the_blob_when_the_row_cannot_be_saved(
        self,
        client: TestClient,
        db_session: Session,
        admin_headers: dict[str, str],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        import app.api.v1.documents as documents_api

        def failing_commit(_session: Session) -> None:
            raise RuntimeError("ownership ledger unavailable")

        monkeypatch.setattr(documents_api.Session, "commit", failing_commit)

        with pytest.raises(RuntimeError, match="ownership ledger"):
            client.post(
                "/api/v1/documents/upload",
                files={"file": ("manual.pdf", PDF_BYTES, "application/pdf")},
                headers=admin_headers,
            )

        # An orphaned blob would only ever be found by the vault audit.
        assert db_session.exec(select(Document)).all() == []
        assert not list((Path(_overlay["data_dir"])).rglob("*.pdf"))


class TestGetDocument:
    def test_returns_the_document(
        self, client: TestClient, admin_headers: dict[str, str], markdown_doc
    ) -> None:
        doc = markdown_doc("Readable", body="hello")

        response = client.get(f"/api/v1/documents/{doc['id']}", headers=admin_headers)

        assert response.status_code == 200, response.text
        assert response.json()["body"] == "hello"

    def test_reports_an_unknown_document_as_not_found(
        self, client: TestClient, admin_headers: dict[str, str]
    ) -> None:
        response = client.get("/api/v1/documents/999999", headers=admin_headers)

        assert response.status_code == 404, response.text
        assert response.json()["detail"] == "document_not_found"

    def test_allows_a_viewer(self, client: TestClient, db_session: Session) -> None:
        collection = taxonomy.resolve_or_create_collection(db_session, "Locked")
        owner = build_user(db_session, "doc-owner")
        _grant(db_session, owner, collection.id, CollectionRole.EDIT)
        viewer = build_user(db_session, "doc-viewer")
        _grant(db_session, viewer, collection.id, CollectionRole.VIEW)
        doc = client.post(
            "/api/v1/documents",
            json={"name": "Secret", "collection_id": collection.id, "body": "x"},
            headers=bearer(owner),
        ).json()

        response = client.get(f"/api/v1/documents/{doc['id']}", headers=bearer(viewer))

        assert response.status_code == 200, response.text


class TestUpdateDocument:
    @pytest.mark.parametrize("name", _INVALID_NAMES)
    def test_rejects_invalid_rename_without_modifying_the_document(
        self, client: TestClient, admin_headers: dict[str, str], markdown_doc, name: str
    ) -> None:
        doc = markdown_doc("Original", body="before")
        path = f"/api/v1/documents/{doc['id']}"
        before = client.get(path, headers=admin_headers)
        assert before.status_code == 200, before.text

        response = client.put(
            path,
            json={"name": name, "body": "after"},
            headers=admin_headers | {"If-Match": before.headers["ETag"]},
        )

        assert response.status_code == 422, response.text
        after = client.get(path, headers=admin_headers)
        assert after.status_code == 200, after.text
        assert after.headers["ETag"] == before.headers["ETag"]
        assert after.json() == before.json()

    @pytest.mark.parametrize("fields", [{}, {"name": None}], ids=["omitted", "null"])
    def test_edits_the_body(
        self,
        client: TestClient,
        admin_headers: dict[str, str],
        markdown_doc,
        fields: dict[str, None],
    ) -> None:
        doc = markdown_doc("Editable", body="before")

        response = client.put(
            f"/api/v1/documents/{doc['id']}",
            json={"body": "after", **fields},
            headers=admin_headers,
        )

        assert response.status_code == 200, response.text
        assert response.json()["body"] == "after"
        assert response.json()["name"] == "Editable"

    @pytest.mark.parametrize("name", _VALID_NAMES)
    def test_renames_without_touching_the_body(
        self, client: TestClient, admin_headers: dict[str, str], markdown_doc, name: str
    ) -> None:
        doc = markdown_doc("Old Name", body="keep")

        response = client.put(
            f"/api/v1/documents/{doc['id']}",
            json={"name": name},
            headers=admin_headers,
        )

        assert response.status_code == 200, response.text
        assert response.json()["name"] == name.strip()
        assert response.json()["body"] == "keep"

    def test_refuses_a_body_on_a_binary_document(
        self, client: TestClient, admin_headers: dict[str, str], uploaded_pdf
    ) -> None:
        doc = uploaded_pdf()

        response = client.put(
            f"/api/v1/documents/{doc['id']}",
            json={"body": "not markdown"},
            headers=admin_headers,
        )

        assert response.status_code == 400, response.text
        assert response.json()["detail"] == "not_a_markdown_document"

    def test_requires_edit_on_the_collection(
        self, client: TestClient, db_session: Session
    ) -> None:
        collection = taxonomy.resolve_or_create_collection(db_session, "Locked")
        owner = build_user(db_session, "doc-owner")
        _grant(db_session, owner, collection.id, CollectionRole.EDIT)
        viewer = build_user(db_session, "doc-viewer")
        _grant(db_session, viewer, collection.id, CollectionRole.VIEW)
        doc = client.post(
            "/api/v1/documents",
            json={"name": "Secret", "collection_id": collection.id, "body": "x"},
            headers=bearer(owner),
        ).json()

        response = client.put(
            f"/api/v1/documents/{doc['id']}",
            json={"body": "y"},
            headers=bearer(viewer),
        )

        assert response.status_code == 403, response.text


class TestTrashDocument:
    def test_removes_it_from_the_list(
        self, client: TestClient, admin_headers: dict[str, str], markdown_doc
    ) -> None:
        doc = markdown_doc("Temporary")

        assert (
            client.delete(
                f"/api/v1/documents/{doc['id']}", headers=admin_headers
            ).status_code
            == 204
        )
        listed = client.get("/api/v1/documents", headers=admin_headers).json()
        assert doc["id"] not in [row["id"] for row in listed]

    def test_requires_edit_on_the_collection(
        self, client: TestClient, db_session: Session
    ) -> None:
        collection = taxonomy.resolve_or_create_collection(db_session, "Locked")
        owner = build_user(db_session, "doc-owner")
        _grant(db_session, owner, collection.id, CollectionRole.EDIT)
        viewer = build_user(db_session, "doc-viewer")
        _grant(db_session, viewer, collection.id, CollectionRole.VIEW)
        doc = client.post(
            "/api/v1/documents",
            json={"name": "Secret", "collection_id": collection.id, "body": "x"},
            headers=bearer(owner),
        ).json()

        response = client.delete(
            f"/api/v1/documents/{doc['id']}", headers=bearer(viewer)
        )

        assert response.status_code == 403, response.text


class TestListDocumentTrash:
    def test_lists_a_trashed_document(
        self, client: TestClient, admin_headers: dict[str, str], markdown_doc
    ) -> None:
        doc = markdown_doc("Trashed")
        client.delete(f"/api/v1/documents/{doc['id']}", headers=admin_headers)

        trashed = client.get("/api/v1/documents/trash", headers=admin_headers).json()

        assert [row["id"] for row in trashed] == [doc["id"]]

    def test_shows_a_user_only_their_own_collections(
        self, client: TestClient, db_session: Session, admin_headers: dict[str, str]
    ) -> None:
        collection = taxonomy.resolve_or_create_collection(db_session, "Shared")
        member = build_user(db_session, "trash-member")
        _grant(db_session, member, collection.id, CollectionRole.EDIT)
        mine = client.post(
            "/api/v1/documents",
            json={"name": "Mine", "collection_id": collection.id, "body": "x"},
            headers=bearer(member),
        ).json()
        theirs = client.post(
            "/api/v1/documents",
            json={"name": "Theirs", "collection_id": None, "body": "x"},
            headers=admin_headers,
        ).json()
        client.delete(f"/api/v1/documents/{mine['id']}", headers=admin_headers)
        client.delete(f"/api/v1/documents/{theirs['id']}", headers=admin_headers)

        trashed = client.get("/api/v1/documents/trash", headers=bearer(member)).json()

        assert [row["id"] for row in trashed] == [mine["id"]]

    def test_returns_nothing_to_a_user_with_no_collection_access(
        self, client: TestClient, db_session: Session, admin_headers: dict[str, str]
    ) -> None:
        doc = client.post(
            "/api/v1/documents",
            json={"name": "Hidden", "collection_id": None, "body": "x"},
            headers=admin_headers,
        ).json()
        client.delete(f"/api/v1/documents/{doc['id']}", headers=admin_headers)
        outsider = build_user(db_session, "trash-outsider")

        trashed = client.get("/api/v1/documents/trash", headers=bearer(outsider)).json()

        assert trashed == []


class TestRestoreDocument:
    def test_brings_the_document_back(
        self, client: TestClient, admin_headers: dict[str, str], markdown_doc
    ) -> None:
        doc = markdown_doc("Restorable")
        client.delete(f"/api/v1/documents/{doc['id']}", headers=admin_headers)

        restored = client.post(
            f"/api/v1/documents/{doc['id']}/restore", headers=admin_headers
        )

        assert restored.status_code == 200, restored.text
        assert (
            client.get(
                f"/api/v1/documents/{doc['id']}", headers=admin_headers
            ).status_code
            == 200
        )

    def test_reports_a_document_that_is_not_trashed_as_not_found(
        self, client: TestClient, admin_headers: dict[str, str], markdown_doc
    ) -> None:
        doc = markdown_doc("Live")

        response = client.post(
            f"/api/v1/documents/{doc['id']}/restore", headers=admin_headers
        )

        assert response.status_code == 404, response.text
        assert response.json()["detail"] == "document_not_found"

    def test_returns_to_the_root_when_its_collection_was_deleted(
        self, client: TestClient, db_session: Session, admin_headers: dict[str, str]
    ) -> None:
        collection = taxonomy.resolve_or_create_collection(db_session, "Manuals")
        doc = client.post(
            "/api/v1/documents",
            json={"name": "Guide", "collection_id": collection.id, "body": "x"},
            headers=admin_headers,
        ).json()
        for path in (f"documents/{doc['id']}", f"collections/{collection.id}"):
            deleted = client.delete(f"/api/v1/{path}", headers=admin_headers)
            assert deleted.status_code == 204, deleted.text

        restored = client.post(
            f"/api/v1/documents/{doc['id']}/restore", headers=admin_headers
        )

        assert restored.status_code == 200, restored.text
        assert restored.json()["collection_id"] is None

    def test_requires_edit_on_the_collection(
        self, client: TestClient, db_session: Session, admin_headers: dict[str, str]
    ) -> None:
        collection = taxonomy.resolve_or_create_collection(db_session, "Locked")
        viewer = build_user(db_session, "restore-viewer")
        _grant(db_session, viewer, collection.id, CollectionRole.VIEW)
        doc = client.post(
            "/api/v1/documents",
            json={"name": "Secret", "collection_id": collection.id, "body": "x"},
            headers=admin_headers,
        ).json()
        client.delete(f"/api/v1/documents/{doc['id']}", headers=admin_headers)

        response = client.post(
            f"/api/v1/documents/{doc['id']}/restore", headers=bearer(viewer)
        )

        assert response.status_code == 403, response.text


class TestPermanentlyDeleteDocument:
    def test_removes_the_row(
        self,
        client: TestClient,
        db_session: Session,
        admin_headers: dict[str, str],
        uploaded_pdf,
    ) -> None:
        doc = uploaded_pdf()
        client.delete(f"/api/v1/documents/{doc['id']}", headers=admin_headers)

        purged = client.delete(
            f"/api/v1/documents/{doc['id']}/permanent", headers=admin_headers
        )

        assert purged.status_code == 204, purged.text
        db_session.expire_all()
        assert db_session.get(Document, doc["id"]) is None

    def test_removes_the_documents_blob(
        self, client: TestClient, admin_headers: dict[str, str], uploaded_pdf
    ) -> None:
        doc = uploaded_pdf()
        key = get_backend().document_file_key(doc["id"], doc["filename"])
        client.delete(f"/api/v1/documents/{doc['id']}", headers=admin_headers)

        client.delete(f"/api/v1/documents/{doc['id']}/permanent", headers=admin_headers)

        assert not get_backend().exists(key)

    def test_removes_an_embedded_image_it_created(
        self,
        client: TestClient,
        db_session: Session,
        admin_headers: dict[str, str],
        uploaded_pdf,
    ) -> None:
        doc = uploaded_pdf()
        backend = get_backend()
        image_name = f"{'a' * 64}.png"
        image_key = backend.document_image_key(doc["id"], image_name)
        store_owned_bytes(
            db_session,
            backend,
            image_key,
            _PNG,
            object_kind="document_image",
        )
        row = db_session.get(Document, doc["id"])
        row.body = f"![image](/api/v1/documents/{doc['id']}/images/{image_name})"
        db_session.add(row)
        db_session.commit()
        client.delete(f"/api/v1/documents/{doc['id']}", headers=admin_headers)

        client.delete(f"/api/v1/documents/{doc['id']}/permanent", headers=admin_headers)

        assert not backend.exists(image_key)

    def test_reports_a_document_that_is_not_trashed_as_not_found(
        self, client: TestClient, admin_headers: dict[str, str], markdown_doc
    ) -> None:
        doc = markdown_doc("Live")

        response = client.delete(
            f"/api/v1/documents/{doc['id']}/permanent", headers=admin_headers
        )

        assert response.status_code == 404, response.text
        assert response.json()["detail"] == "document_not_found"

    def test_refuses_when_storage_ownership_is_unverified(
        self,
        client: TestClient,
        admin_headers: dict[str, str],
        markdown_doc,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        import app.api.v1.documents as documents_api
        from app.modules.storage.storage_ownership import UnsafeStorageDeleteError

        doc = markdown_doc("Unverifiable")
        client.delete(f"/api/v1/documents/{doc['id']}", headers=admin_headers)

        def unverified(*_args: object, **_kwargs: object):
            raise UnsafeStorageDeleteError("no receipt for this key")

        monkeypatch.setattr(documents_api, "hard_delete_document", unverified)

        response = client.delete(
            f"/api/v1/documents/{doc['id']}/permanent", headers=admin_headers
        )

        assert response.status_code == 409, response.text
        assert response.json()["detail"] == "storage_ownership_unverified"

    def test_keeps_the_document_when_it_refuses(
        self,
        client: TestClient,
        db_session: Session,
        admin_headers: dict[str, str],
        markdown_doc,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        import app.api.v1.documents as documents_api
        from app.modules.storage.storage_ownership import UnsafeStorageDeleteError

        doc = markdown_doc("Unverifiable")
        client.delete(f"/api/v1/documents/{doc['id']}", headers=admin_headers)

        def unverified(*_args: object, **_kwargs: object):
            raise UnsafeStorageDeleteError("no receipt for this key")

        monkeypatch.setattr(documents_api, "hard_delete_document", unverified)
        client.delete(f"/api/v1/documents/{doc['id']}/permanent", headers=admin_headers)

        db_session.expire_all()
        assert db_session.get(Document, doc["id"]) is not None

    def test_rejects_a_non_superuser(
        self,
        client: TestClient,
        db_session: Session,
        admin_headers: dict[str, str],
        markdown_doc,
    ) -> None:
        doc = markdown_doc("Purgeable")
        client.delete(f"/api/v1/documents/{doc['id']}", headers=admin_headers)
        operator = build_user(db_session, "purge-operator")

        response = client.delete(
            f"/api/v1/documents/{doc['id']}/permanent", headers=bearer(operator)
        )

        assert response.status_code == 403, response.text


class TestGetDocumentFile:
    @pytest.mark.parametrize(
        "filename",
        [
            "calculations.xls",
            "calculations.xlsx",
            "guide.doc",
            "guide.docx",
            "slices.ctb",
            "slices.goo",
            "project.custom",
        ],
        ids=str,
    )
    def test_downloads_arbitrary_binary_bytes(
        self, client, admin_headers, make_collection, filename
    ):
        collection = make_collection()
        content = bytes([0, 255, 128, 1, 2, 3, 0])
        response = client.post(
            "/api/v1/documents/upload",
            headers=admin_headers,
            data={"collection_id": str(collection.id)},
            files={"file": (filename, content, "application/octet-stream")},
        )
        assert response.status_code == 201, response.text
        doc = response.json()
        assert doc["kind"] == "other"
        assert doc["collection_id"] == collection.id

        downloaded = client.get(
            f"/api/v1/documents/{doc['id']}/file", headers=admin_headers
        )

        assert downloaded.content == content
        assert downloaded.headers["content-type"] == "application/octet-stream"
        assert downloaded.headers["x-content-type-options"] == "nosniff"
        assert "attachment" in downloaded.headers["content-disposition"]
        assert filename in downloaded.headers["content-disposition"]

    def test_serves_an_uploaded_guide_image_with_its_image_type(
        self, client: TestClient, db_session: Session, admin_headers: dict[str, str]
    ) -> None:
        aggregate = build_multipart_model(db_session, "Lamp")
        uploaded = client.post(
            "/api/v1/documents/upload",
            data={"multipart_model_id": str(aggregate.id)},
            files={"file": ("diagram.png", _PNG, "image/png")},
            headers=admin_headers,
        ).json()

        response = client.get(
            f"/api/v1/documents/{uploaded['id']}/file", headers=admin_headers
        )

        assert response.status_code == 200
        assert response.headers["content-type"] == "image/png"
        assert response.content == _PNG

    def test_serves_the_stored_blob(
        self, client: TestClient, admin_headers: dict[str, str], uploaded_pdf
    ) -> None:
        doc = uploaded_pdf()

        response = client.get(
            f"/api/v1/documents/{doc['id']}/file", headers=admin_headers
        )

        assert response.status_code == 200, response.text
        assert response.content == PDF_BYTES

    def test_reports_a_markdown_document_as_having_no_file(
        self, client: TestClient, admin_headers: dict[str, str], markdown_doc
    ) -> None:
        doc = markdown_doc("MD only")

        response = client.get(
            f"/api/v1/documents/{doc['id']}/file", headers=admin_headers
        )

        assert response.status_code == 404, response.text
        assert response.json()["detail"] == "no_file"

    def test_reports_a_missing_blob(
        self, client: TestClient, admin_headers: dict[str, str], uploaded_pdf
    ) -> None:
        doc = uploaded_pdf()
        key = get_backend().document_file_key(doc["id"], doc["filename"])
        direct = get_backend().direct_path(key)
        assert direct is not None
        direct.unlink()  # loss outside PrintStash; unchecked delete is disabled

        response = client.get(
            f"/api/v1/documents/{doc['id']}/file", headers=admin_headers
        )

        assert response.status_code == 404, response.text
        assert response.json()["detail"] == "file_blob_missing"


class TestUploadDocumentImage:
    def test_returns_a_url_that_serves_the_image(
        self, client: TestClient, admin_headers: dict[str, str], markdown_doc
    ) -> None:
        doc = markdown_doc("Illustrated")

        uploaded = client.post(
            f"/api/v1/documents/{doc['id']}/images",
            files={"file": ("p.png", _PNG, "image/png")},
            headers=admin_headers,
        )

        assert uploaded.status_code == 201, uploaded.text
        assert client.get(uploaded.json()["url"], headers=admin_headers).content == _PNG

    def test_rejects_an_unsupported_image_type(
        self, client: TestClient, admin_headers: dict[str, str], markdown_doc
    ) -> None:
        doc = markdown_doc("Illustrated")

        response = client.post(
            f"/api/v1/documents/{doc['id']}/images",
            files={"file": ("notes.svg", b"<svg/>", "image/svg+xml")},
            headers=admin_headers,
        )

        assert response.status_code == 400, response.text
        assert response.json()["detail"] == "unsupported_image_type"

    def test_rejects_an_empty_file(
        self, client: TestClient, admin_headers: dict[str, str], markdown_doc
    ) -> None:
        doc = markdown_doc("Illustrated")

        response = client.post(
            f"/api/v1/documents/{doc['id']}/images",
            files={"file": ("empty.png", b"", "image/png")},
            headers=admin_headers,
        )

        assert response.status_code == 400, response.text
        assert response.json()["detail"] == "empty_file"

    def test_rejects_an_image_over_the_per_image_cap(
        self, client: TestClient, admin_headers: dict[str, str], markdown_doc
    ) -> None:
        # The per-image cap is min(10 MB, max_upload_bytes); at the default 512 MB
        # global limit an 11 MB image trips only this narrower check, so it reaches
        # the handler rather than the request-body middleware.
        doc = markdown_doc("Illustrated")

        response = client.post(
            f"/api/v1/documents/{doc['id']}/images",
            files={"file": ("big.png", _PNG + b"x" * (11 * 1024 * 1024), "image/png")},
            headers=admin_headers,
        )

        assert response.status_code == 413, response.text
        assert response.json()["detail"] == "upload_too_large"

    @pytest.mark.asyncio
    async def test_rejects_an_image_that_declared_no_size(
        self, db_session: Session, admin: User, markdown_doc
    ) -> None:
        # Starlette fills `UploadFile.size` for a multipart part, so over HTTP the
        # declared-size check always fires first. A caller that does not — the
        # extension's own upload path constructs the file itself — is what the
        # second, post-buffer check is there for, and this is the only way to
        # reach it. Called directly for that reason, not for convenience.
        doc = markdown_doc("Illustrated")
        oversized = UploadFile(
            filename="big.png",
            file=io.BytesIO(_PNG + b"x" * (11 * 1024 * 1024)),
            size=None,
        )

        with pytest.raises(HTTPException) as raised:
            await documents_router.upload_document_image(
                document_id=doc["id"],
                file=oversized,
                actor=CommandActor.from_user(admin),
            )

        assert raised.value.status_code == 413
        assert raised.value.detail == "upload_too_large"

    def test_refuses_to_overwrite_an_occupied_destination(
        self, client: TestClient, admin_headers: dict[str, str], markdown_doc
    ) -> None:
        doc = markdown_doc("Collision")
        name = f"{hashlib.sha256(_PNG).hexdigest()}.png"
        occupied = Path(get_backend().document_image_key(doc["id"], name))
        occupied.parent.mkdir(parents=True, exist_ok=True)
        occupied.write_bytes(b"not the uploaded image")

        response = client.post(
            f"/api/v1/documents/{doc['id']}/images",
            files={"file": ("p.png", _PNG, "image/png")},
            headers=admin_headers,
        )

        assert response.status_code == 409, response.text
        assert response.json()["detail"] == "storage_destination_exists"

    def test_leaves_the_occupied_bytes_alone(
        self, client: TestClient, admin_headers: dict[str, str], markdown_doc
    ) -> None:
        doc = markdown_doc("Collision")
        name = f"{hashlib.sha256(_PNG).hexdigest()}.png"
        occupied = Path(get_backend().document_image_key(doc["id"], name))
        occupied.parent.mkdir(parents=True, exist_ok=True)
        occupied.write_bytes(b"not the uploaded image")

        client.post(
            f"/api/v1/documents/{doc['id']}/images",
            files={"file": ("p.png", _PNG, "image/png")},
            headers=admin_headers,
        )

        assert occupied.read_bytes() == b"not the uploaded image"

    def test_rolls_back_the_image_when_the_receipt_cannot_be_recorded(
        self,
        client: TestClient,
        admin_headers: dict[str, str],
        markdown_doc,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        import app.api.v1.documents as documents_api

        doc = markdown_doc("Illustrated")
        name = f"{hashlib.sha256(_PNG).hexdigest()}.png"
        key = get_backend().document_image_key(doc["id"], name)

        def failing_commit(_session: Session) -> None:
            raise RuntimeError("ownership ledger unavailable")

        monkeypatch.setattr(documents_api.Session, "commit", failing_commit)

        with pytest.raises(RuntimeError, match="ownership ledger"):
            client.post(
                f"/api/v1/documents/{doc['id']}/images",
                files={"file": ("p.png", _PNG, "image/png")},
                headers=admin_headers,
            )

        assert not get_backend().exists(key)


class TestGetDocumentImage:
    def test_rejects_a_name_that_is_not_a_content_hash(
        self, client: TestClient, admin_headers: dict[str, str], markdown_doc
    ) -> None:
        doc = markdown_doc("Illustrated")

        response = client.get(
            f"/api/v1/documents/{doc['id']}/images/not-a-valid-hash.png",
            headers=admin_headers,
        )

        assert response.status_code == 404, response.text
        assert response.json()["detail"] == "image_not_found"

    def test_reports_a_missing_image(
        self, client: TestClient, admin_headers: dict[str, str], markdown_doc
    ) -> None:
        doc = markdown_doc("Illustrated")

        response = client.get(
            f"/api/v1/documents/{doc['id']}/images/{'0' * 64}.png",
            headers=admin_headers,
        )

        assert response.status_code == 404, response.text
        assert response.json()["detail"] == "image_not_found"


class TestDocumentUploadExecution:
    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "filename,data,media_type",
        [
            ("guide.pdf", PDF_BYTES, "application/pdf"),
            ("guide.md", b"# Guide", "text/markdown"),
        ],
    )
    async def test_owns_upload_sessions(
        self, app, db_session, admin_headers, filename, data, media_type
    ):
        from threading import get_ident

        from app.db.session import get_session_factory, override_session_factory
        from tests.fakes.thread_sessions import ThreadBoundSessionFactory

        factory = ThreadBoundSessionFactory(db_session.get_bind())
        previous = get_session_factory()
        override_session_factory(factory)
        try:
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://test"
            ) as client:
                response = await client.post(
                    "/api/v1/documents/upload",
                    headers=admin_headers,
                    files={"file": (filename, data, media_type)},
                )
        finally:
            override_session_factory(previous)
        assert response.status_code == 201, response.text
        assert factory.opened_count > 0
        assert factory.active_count == 0
        assert get_ident() not in factory.thread_ids

    @pytest.mark.asyncio
    async def test_keeps_health_responsive_during_publication(
        self, app, admin_headers, monkeypatch
    ):
        loop = asyncio.get_running_loop()
        observations = []
        publish = document_uploads.prepare_stream
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:

            def delayed_publication(*args, **kwargs):
                health = asyncio.run_coroutine_threadsafe(
                    client.get("/api/v1/health"), loop
                )
                try:
                    observations.append(health.result(timeout=2).status_code)
                except TimeoutError:
                    health.cancel()
                    observations.append(None)
                return publish(*args, **kwargs)

            monkeypatch.setattr(document_uploads, "prepare_stream", delayed_publication)
            response = await client.post(
                "/api/v1/documents/upload",
                headers=admin_headers,
                files={"file": ("guide.pdf", PDF_BYTES, "application/pdf")},
            )
        assert response.status_code == 201, response.text
        assert observations == [200]


class TestDocumentImageExecution:
    @pytest.mark.asyncio
    async def test_owns_upload_sessions(
        self, app, db_session, admin_headers, make_document
    ):
        from threading import get_ident

        from app.db.session import get_session_factory, override_session_factory
        from tests.fakes.thread_sessions import ThreadBoundSessionFactory

        doc = make_document("Illustrated")
        factory = ThreadBoundSessionFactory(db_session.get_bind())
        previous = get_session_factory()
        override_session_factory(factory)
        try:
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://test"
            ) as client:
                response = await client.post(
                    f"/api/v1/documents/{doc.id}/images",
                    headers=admin_headers,
                    files={"file": ("pic.png", _PNG, "image/png")},
                )
        finally:
            override_session_factory(previous)
        assert response.status_code == 201, response.text
        assert factory.opened_count > 0
        assert factory.active_count == 0
        assert get_ident() not in factory.thread_ids

    @pytest.mark.asyncio
    async def test_keeps_health_responsive_during_publication(
        self, app, admin_headers, make_document, monkeypatch
    ):
        doc = make_document("Illustrated")
        loop = asyncio.get_running_loop()
        observations = []
        publish = documents_router.prepare_bytes
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:

            def delayed_publication(*args, **kwargs):
                health = asyncio.run_coroutine_threadsafe(
                    client.get("/api/v1/health"), loop
                )
                try:
                    observations.append(health.result(timeout=2).status_code)
                except TimeoutError:
                    health.cancel()
                    observations.append(None)
                return publish(*args, **kwargs)

            monkeypatch.setattr(documents_router, "prepare_bytes", delayed_publication)
            response = await client.post(
                f"/api/v1/documents/{doc.id}/images",
                headers=admin_headers,
                files={"file": ("pic.png", _PNG, "image/png")},
            )
        assert response.status_code == 201, response.text
        assert observations == [200]


class TestImageCommitAcknowledgement:
    @pytest.mark.asyncio
    @pytest.mark.parametrize("owner_kind", ["document", "collection"])
    async def test_lost_commit_acknowledgement_preserves_adopted_image(
        self,
        app,
        db_session,
        admin_headers,
        make_document,
        make_collection,
        monkeypatch,
        owner_kind,
    ):
        from app.db.models import OwnedStorageObject, StorageObjectState
        from app.modules.storage.storage_backend.runtime import get_backend

        owner = make_document() if owner_kind == "document" else make_collection()
        db_session.commit()
        backend = get_backend()
        name = hashlib.sha256(_PNG).hexdigest() + ".png"
        key = (
            backend.document_image_key(owner.id, name)
            if owner_kind == "document"
            else backend.collection_image_key(owner.id, name)
        )
        route = (
            f"/api/v1/documents/{owner.id}/images"
            if owner_kind == "document"
            else f"/api/v1/collections/{owner.id}/images"
        )
        original_commit = Session.commit
        lost = False

        def lost_acknowledgement(session):
            nonlocal lost
            adopting = (
                session.exec(
                    select(OwnedStorageObject).where(
                        OwnedStorageObject.key == key,
                        OwnedStorageObject.state == StorageObjectState.COMMITTED,
                    )
                ).first()
                is not None
            )
            original_commit(session)
            if adopting and not lost:
                lost = True
                raise RuntimeError("commit acknowledgement lost")

        monkeypatch.setattr(Session, "commit", lost_acknowledgement)
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            with pytest.raises(RuntimeError, match="commit acknowledgement lost"):
                await client.post(
                    route,
                    headers=admin_headers,
                    files={"file": ("image.png", _PNG, "image/png")},
                )
        assert lost
        assert backend.read_bytes(key) == _PNG
        db_session.expire_all()
        proof = db_session.exec(
            select(OwnedStorageObject).where(OwnedStorageObject.key == key)
        ).one()
        assert proof.state is StorageObjectState.COMMITTED


class TestBinaryCommitAcknowledgement:
    @pytest.mark.asyncio
    async def test_lost_final_commit_acknowledgement_keeps_binary_publication(
        self, app, db_session, admin_headers, monkeypatch
    ):
        from app.db.models import Document, OwnedStorageObject, StorageObjectState
        from app.modules.storage.storage_backend.runtime import get_backend

        db_session.commit()
        original_commit = Session.commit
        lost = False

        def lose_final_acknowledgement(session):
            nonlocal lost
            adopting = (
                session.exec(
                    select(OwnedStorageObject).where(
                        OwnedStorageObject.object_kind == "document_file",
                        OwnedStorageObject.state == StorageObjectState.COMMITTED,
                    )
                ).first()
                is not None
            )
            original_commit(session)
            if adopting and not lost:
                lost = True
                raise RuntimeError("final commit acknowledgement lost")

        monkeypatch.setattr(Session, "commit", lose_final_acknowledgement)
        data = b"%PDF-adopted-document"
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            with pytest.raises(RuntimeError, match="final commit acknowledgement lost"):
                await client.post(
                    "/api/v1/documents/upload",
                    headers=admin_headers,
                    data={"name": "Guide"},
                    files={"file": ("guide.pdf", data, "application/pdf")},
                )
        assert lost
        db_session.expire_all()
        doc = db_session.exec(select(Document).where(Document.name == "Guide")).one()
        assert doc.filename == "guide.pdf"
        backend = get_backend()
        key = backend.document_file_key(doc.id, doc.filename)
        assert backend.read_bytes(key) == data
        proof = db_session.exec(
            select(OwnedStorageObject).where(OwnedStorageObject.key == key)
        ).one()
        assert proof.state is StorageObjectState.COMMITTED


class TestModelDocuments:
    @pytest.mark.parametrize(
        "filename",
        [
            "assembly.pdf",
            "assembly.jpg",
            "assembly.png",
            "assembly.mp4",
            "assembly.mov",
        ],
    )
    def test_model_documents_round_trip(
        self,
        filename: str,
        client: TestClient,
        db_session: Session,
        admin_headers: dict[str, str],
    ) -> None:
        model = build_model(db_session)
        other = build_model(db_session)
        scope = f"?model_id={model.id}"
        payload = b"original attachment bytes"
        response = client.post(
            "/api/v1/documents/upload",
            files={"file": (filename, payload)},
            data={"model_id": model.id},
            headers=admin_headers,
        )
        assert response.status_code == 201, response.text
        document = response.json()
        assert document["model_id"] == model.id
        assert document["filename"] == filename
        assert (
            client.get(
                f"/api/v1/documents/{document['id']}/file", headers=admin_headers
            ).content
            == payload
        )
        assert [
            item["id"]
            for item in client.get(
                f"/api/v1/documents{scope}", headers=admin_headers
            ).json()
        ] == [document["id"]]
        for query in ("", f"?model_id={other.id}"):
            assert document["id"] not in {
                item["id"]
                for item in client.get(
                    f"/api/v1/documents{query}", headers=admin_headers
                ).json()
            }

    def test_model_document_access_follows_model(
        self, client: TestClient, db_session: Session, admin_headers: dict[str, str]
    ) -> None:
        source = build_collection(db_session, "Document source")
        destination = build_collection(db_session, "Document destination")
        model = build_model(db_session, collection=source)
        viewer = build_user(db_session, "model-document-viewer")
        _grant(db_session, viewer, source.id, CollectionRole.VIEW)
        scope = f"/api/v1/documents?model_id={model.id}"
        upload = {
            "files": {"file": ("guide.pdf", PDF_BYTES)},
            "data": {"model_id": model.id},
        }
        headers = bearer(viewer)
        assert (
            client.post(
                "/api/v1/documents/upload", headers=headers, **upload
            ).status_code
            == 403
        )
        created = client.post(
            "/api/v1/documents/upload", headers=admin_headers, **upload
        )
        assert created.status_code == 201, created.text
        doc_id = created.json()["id"]
        path = f"/api/v1/documents/{doc_id}"
        assert client.get(scope, headers=headers).json()[0]["id"] == doc_id
        assert client.get(f"{path}/file", headers=headers).content == PDF_BYTES
        assert client.delete(path, headers=headers).status_code == 403

        model.collection_id = destination.id
        db_session.add(model)
        db_session.commit()
        assert client.get(scope, headers=headers).status_code == 403
        assert client.get(path, headers=headers).status_code == 403
        assert client.get(f"{path}/file", headers=headers).status_code == 403
        _grant(db_session, viewer, destination.id, CollectionRole.EDIT)
        assert (
            client.get(path, headers=headers).json()["collection_id"] == destination.id
        )
        assert (
            client.put(
                path, json={"name": "Assembly guide"}, headers=headers
            ).status_code
            == 200
        )
        assert client.delete(path, headers=headers).status_code == 204
        assert [
            item["id"]
            for item in client.get("/api/v1/documents/trash", headers=headers).json()
        ] == [doc_id]
        assert client.post(f"{path}/restore", headers=headers).status_code == 200
        assert client.get(f"{path}/file", headers=headers).content == PDF_BYTES

    def test_model_document_visibility_lifecycle(
        self, client: TestClient, db_session: Session, admin_headers: dict[str, str]
    ) -> None:
        model = build_model(db_session)
        model_path = f"/api/v1/models/{model.id}"
        doc = client.post(
            "/api/v1/documents/upload",
            files={"file": ("guide.pdf", PDF_BYTES)},
            data={"model_id": model.id},
            headers=admin_headers,
        ).json()
        doc_path = f"/api/v1/documents/{doc['id']}"
        assert client.delete(model_path, headers=admin_headers).status_code == 204
        assert client.get(f"{doc_path}/file", headers=admin_headers).status_code == 404
        assert (
            client.post(f"{model_path}/restore", headers=admin_headers).status_code
            == 200
        )
        assert (
            client.get(f"{doc_path}/file", headers=admin_headers).content == PDF_BYTES
        )
        assert client.delete(model_path, headers=admin_headers).status_code == 204
        assert (
            client.delete(f"{model_path}/purge", headers=admin_headers).status_code
            == 200
        )
        assert db_session.get(Document, doc["id"]) is None
        backend = get_backend()
        assert not backend.exists(backend.document_file_key(doc["id"], doc["filename"]))

    def test_rejects_invalid_model_document_owner(
        self, client: TestClient, db_session: Session, admin_headers: dict[str, str]
    ) -> None:
        model = build_model(db_session, trashed=True)
        path = "/api/v1/documents"
        assert (
            client.get(f"{path}?model_id={model.id}", headers=admin_headers).status_code
            == 404
        )
        assert (
            client.get(
                f"{path}?model_id={model.id}&direct=true", headers=admin_headers
            ).status_code
            == 400
        )
        for data, expected in (
            ({"model_id": model.id}, 404),
            ({"model_id": model.id, "collection_id": 1}, 400),
            ({"model_id": model.id, "multipart_model_id": 1}, 400),
        ):
            response = client.post(
                f"{path}/upload",
                files={"file": ("guide.pdf", PDF_BYTES)},
                data=data,
                headers=admin_headers,
            )
            assert response.status_code == expected, response.text

    def test_embedded_model_document_images_use_private_caching(
        self, client: TestClient, db_session: Session, admin_headers: dict[str, str]
    ) -> None:
        model = build_model(db_session)
        document = client.post(
            "/api/v1/documents/upload",
            files={"file": ("guide.md", b"# Assembly")},
            data={"model_id": model.id},
            headers=admin_headers,
        ).json()
        upload = client.post(
            f"/api/v1/documents/{document['id']}/images",
            files={"file": ("photo.png", _PNG)},
            headers=admin_headers,
        )
        assert upload.status_code == 201, upload.text
        image = client.get(upload.json()["url"], headers=admin_headers)
        assert image.content == _PNG
        assert image.headers["cache-control"] == "private, no-store"


class TestDocumentListingScale:
    def test_model_document_summaries_exclude_bodies_at_every_page_size(
        self, client, admin_headers, make_model, make_document, sql_statements
    ):
        model = make_model("Manuals")
        sizes = []
        ids = []
        for i in range(24):
            ids.append(
                make_document(f"Guide {i}", model_id=model.id, body="m" * 8192).id
            )
            if i in (3, 23):
                with sql_statements.recording():
                    response = client.get(
                        "/api/v1/documents",
                        params={"model_id": model.id, "limit": i + 1},
                        headers=admin_headers,
                    )
                assert [row["id"] for row in response.json()] == ids[::-1]
                assert all(
                    "documents.body" not in record.sql
                    for record in sql_statements.statements
                )
                sizes.append(sql_statements.count)
        assert sizes[0] == sizes[1]

    @pytest.mark.parametrize("trashed", [False, True])
    def test_document_listing_resolves_roles_once_per_result_set(
        self,
        client,
        db_session,
        make_document,
        make_collection,
        make_user,
        sql_statements,
        trashed,
    ):
        viewer = make_user()
        shared = make_collection("Shared")
        grant_collection_role(db_session, viewer, shared)
        headers = bearer(viewer)
        path = "/api/v1/documents/trash" if trashed else "/api/v1/documents"
        expected = {}
        counts = []
        for i in range(6):
            collection = make_collection(f"Folder {i}", parent=shared)
            doc = make_document(collection_id=collection.id, trashed=trashed)
            expected[doc.id] = (collection.path, "view")
            if i in (0, 5):
                client.get(path, headers=headers)
                with sql_statements.recording():
                    response = client.get(path, headers=headers)
                assert response.status_code == 200
                assert {
                    row["id"]: (row["collection"], row["effective_role"])
                    for row in response.json()
                } == expected
                counts.append(sql_statements.count)
        assert counts[0] == counts[1]

    def test_filtered_document_page_cost_is_independent_of_hidden_siblings(
        self,
        client,
        db_session,
        make_document,
        make_collection,
        make_user,
        sql_statements,
    ):
        viewer = make_user()
        shared, private = make_collection("Shared"), make_collection("Private")
        child = make_collection("Manuals", parent=shared)
        grant_collection_role(db_session, viewer, shared)
        headers = bearer(viewer)
        expected = []
        counts = []
        for i in range(48):
            visible = i % 4 == 0
            doc = make_document(
                f"Guide {i}", collection_id=child.id if visible else private.id
            )
            if visible:
                expected.append(doc.id)
            if i in (15, 47):
                params = {
                    "collection": shared.path,
                    "q": "guide",
                    "offset": 1,
                    "limit": 2,
                }
                with sql_statements.recording():
                    response = client.get(
                        "/api/v1/documents", headers=headers, params=params
                    )
                assert response.status_code == 200
                assert [row["id"] for row in response.json()] == expected[::-1][1:3]
                counts.append(
                    (sql_statements.count, sql_statements.max_bound_parameters)
                )
        assert counts[0] == counts[1]


class TestSharedDocuments:
    def test_requires_login(self, client: TestClient) -> None:
        assert client.get("/api/v1/documents/shared?model_id=1").status_code == 401

    def test_requires_model_access(
        self, client: TestClient, make_collection, make_model, make_user
    ) -> None:
        model = make_model(collection=make_collection())
        viewer = make_user("outsider")
        response = client.get(
            f"/api/v1/documents/shared?model_id={model.id}", headers=bearer(viewer)
        )
        assert response.status_code == 403

    def test_shares_one_current_guide(
        self,
        client: TestClient,
        make_collection,
        make_model,
        admin_headers,
        markdown_doc,
    ) -> None:
        kit = make_collection("Kit")
        models = [make_model(collection=kit) for _ in range(2)]
        guide = markdown_doc("Assembly", collection_id=kit.id)
        assert guide["model_visibility"] == "direct"
        note = markdown_doc("Note", model_id=models[0].id)
        path = f"/api/v1/documents/{guide['id']}"
        before = client.get(path, headers=admin_headers)
        saved = client.put(
            path,
            json={"name": "Revised"},
            headers=admin_headers | {"If-Match": before.headers["ETag"]},
        )
        assert saved.status_code == 200
        for model in models:
            shared = client.get(
                f"/api/v1/documents/shared?model_id={model.id}", headers=admin_headers
            )
            assert shared.json() == [
                {
                    "id": guide["id"],
                    "name": "Revised",
                    "collection_id": kit.id,
                    "collection_name": "Kit",
                }
            ]
            own = client.get(
                f"/api/v1/documents?model_id={model.id}", headers=admin_headers
            )
            assert [doc["id"] for doc in own.json()] == (
                [note["id"]] if model is models[0] else []
            )

    def test_filters_before_paging(
        self,
        client: TestClient,
        db_session: Session,
        markdown_doc,
        make_collection,
        make_model,
        make_user,
        make_multipart_model,
        make_document,
    ) -> None:
        private = make_collection("Private")
        kit = make_collection("Kit", parent=private)
        parts = make_collection("Parts", parent=kit)
        model = make_model(collection=parts)
        viewer = make_user("viewer")
        for source in (parts, kit):
            _grant(db_session, viewer, source.id, CollectionRole.VIEW)
        guide = markdown_doc(
            "Assembly", collection_id=kit.id, model_visibility="subtree"
        )
        markdown_doc("Private", collection_id=private.id, model_visibility="subtree")
        markdown_doc("Local", collection_id=kit.id)
        markdown_doc("Hidden", collection_id=parts.id, model_visibility="collection")
        aggregate = make_multipart_model(collection=parts)
        markdown_doc("Multipart", multipart_model_id=aggregate.id)
        make_document(collection_id=parts.id, trashed=True)
        sibling = make_collection("Other", parent=kit)
        _grant(db_session, viewer, sibling.id, CollectionRole.VIEW)
        markdown_doc("Unrelated", collection_id=sibling.id, model_visibility="subtree")
        local = markdown_doc("Part", collection_id=parts.id)
        url = f"/api/v1/documents/shared?model_id={model.id}&limit=1"
        pages = [
            client.get(f"{url}&offset={offset}", headers=bearer(viewer)).json()
            for offset in range(3)
        ]
        assert pages == [
            [
                {
                    "id": local["id"],
                    "name": "Part",
                    "collection_id": parts.id,
                    "collection_name": "Parts",
                }
            ],
            [
                {
                    "id": guide["id"],
                    "name": "Assembly",
                    "collection_id": kit.id,
                    "collection_name": "Kit",
                }
            ],
            [],
        ]

    def test_follows_current_membership(
        self,
        client: TestClient,
        db_session: Session,
        admin_headers,
        markdown_doc,
        make_collection,
        make_model,
    ) -> None:
        kit = make_collection("Kit")
        model = make_model(collection=kit)
        guide = markdown_doc(collection_id=kit.id)
        url = f"/api/v1/documents/shared?model_id={model.id}"
        assert client.get(url, headers=admin_headers).json()[0]["id"] == guide["id"]
        model.collection_id = make_collection("Elsewhere").id
        db_session.add(model)
        db_session.commit()
        assert client.get(url, headers=admin_headers).json() == []
        assert (
            client.delete(
                f"/api/v1/models/{model.id}", headers=admin_headers
            ).status_code
            == 204
        )
        assert client.get(url, headers=admin_headers).status_code == 404
        assert (
            client.get(
                f"/api/v1/documents/{guide['id']}", headers=admin_headers
            ).status_code
            == 200
        )

    @pytest.mark.parametrize(("scope", "status"), [("subtree", 400), ("invalid", 422)])
    def test_rejects_invalid_visibility(
        self,
        client: TestClient,
        db_session: Session,
        admin_headers,
        scope,
        status,
        make_model,
    ) -> None:
        model = make_model()
        response = client.post(
            "/api/v1/documents",
            json={"name": "Note", "model_id": model.id, "model_visibility": scope},
            headers=admin_headers,
        )
        assert response.status_code == status
        assert db_session.exec(select(Document)).all() == []

    def test_upload_scope_reaches_nested_models(
        self, client: TestClient, admin_headers, make_collection, make_model
    ) -> None:
        kit = make_collection("Kit")
        parts = make_collection("Parts", parent=kit)
        model = make_model(collection=make_collection("Fasteners", parent=parts))
        uploaded = client.post(
            "/api/v1/documents/upload",
            data={"collection_id": kit.id, "model_visibility": "subtree"},
            files={"file": ("Assembly.pdf", PDF_BYTES, "application/pdf")},
            headers=admin_headers,
        )
        assert uploaded.status_code == 201, uploaded.text
        shared = client.get(
            f"/api/v1/documents/shared?model_id={model.id}", headers=admin_headers
        )
        assert [doc["id"] for doc in shared.json()] == [uploaded.json()["id"]]
