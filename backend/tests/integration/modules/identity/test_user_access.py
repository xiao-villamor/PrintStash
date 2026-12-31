"""Reading and giving access from the person's side.

Settings asks "what can this person open?", which the per-collection and
per-printer grant lists cannot answer without one request per resource.
"""

from __future__ import annotations

import base64
import json

import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session, select

from app.core.time import utcnow
from app.db.models import (
    CollectionPermission,
    CollectionRole,
    PrinterRole,
    User,
)
from app.db.models.cameras import CameraRole
from tests._statements import StatementLog
from tests.factories import (
    bearer,
    build_collection,
    build_model,
    build_printer,
    build_user,
    grant_camera_role,
    grant_collection_role,
    grant_printer_role,
)


def _cursor(position: object) -> str:
    return base64.urlsafe_b64encode(json.dumps(position).encode()).decode()


ENDPOINTS = [
    pytest.param("get", "/api/v1/admin/user-access", id="counts"),
    pytest.param("get", "/api/v1/admin/users/{user}/collections", id="collections"),
    pytest.param("post", "/api/v1/admin/users/{user}/collections", id="grant"),
    pytest.param("get", "/api/v1/admin/users/{user}/printers", id="printers"),
]


def _grants(session: Session, user: User) -> dict[int, tuple[CollectionRole, bool]]:
    session.expire_all()
    return {
        row.collection_id: (row.role, row.include_descendants)
        for row in session.exec(
            select(CollectionPermission).where(CollectionPermission.user_id == user.id)
        ).all()
    }


class TestAuthorization:
    @pytest.mark.parametrize(("method", "path"), ENDPOINTS)
    def test_requires_a_session(
        self, client: TestClient, method: str, path: str
    ) -> None:
        response = client.request(method, path.format(user=1))

        assert response.status_code == 401

    @pytest.mark.parametrize(("method", "path"), ENDPOINTS)
    def test_refuses_a_member(
        self,
        client: TestClient,
        db_session: Session,
        method: str,
        path: str,
    ) -> None:
        member = build_user(db_session, "member")

        response = client.request(
            method,
            path.format(user=member.id),
            headers=bearer(member),
            json={"collection_ids": [1], "role": "admin"} if method == "post" else None,
        )

        assert response.status_code == 403

    @pytest.mark.parametrize(("method", "path"), ENDPOINTS[1:])
    def test_does_not_find_a_removed_account(
        self,
        client: TestClient,
        db_session: Session,
        auth_headers: dict[str, str],
        method: str,
        path: str,
    ) -> None:
        removed = build_user(db_session, "removed", deleted_at=utcnow())

        response = client.request(
            method,
            path.format(user=removed.id),
            headers=auth_headers,
            json={"collection_ids": [1], "role": "view"} if method == "post" else None,
        )

        assert response.status_code == 404
        assert response.json()["detail"] == "user_not_found"


class TestCounts:
    def _read(self, client: TestClient, headers: dict[str, str]) -> dict:
        response = client.get("/api/v1/admin/user-access", headers=headers)
        assert response.status_code == 200, response.text
        return response.json()

    def test_counts_what_each_account_was_given(
        self, client: TestClient, db_session: Session, auth_headers: dict[str, str]
    ) -> None:
        maker = build_user(db_session, "maker")
        guest = build_user(db_session, "guest")
        grant_collection_role(db_session, maker, build_collection(db_session, "Parts"))
        grant_collection_role(db_session, maker, build_collection(db_session, "Minis"))
        grant_printer_role(db_session, maker, build_printer(db_session, name="Voron"))
        build_printer(db_session, name="Prusa")

        body = self._read(client, auth_headers)

        assert body["printer_count"] == 2
        counts = {row["user_id"]: row for row in body["users"]}
        assert counts[maker.id] == {
            "user_id": maker.id,
            "collections": 2,
            "printers": 1,
        }
        assert counts[guest.id] == {
            "user_id": guest.id,
            "collections": 0,
            "printers": 0,
        }

    def test_leaves_out_what_is_in_the_trash(
        self, client: TestClient, db_session: Session, auth_headers: dict[str, str]
    ) -> None:
        maker = build_user(db_session, "maker")
        grant_collection_role(
            db_session, maker, build_collection(db_session, "Old", trashed=True)
        )
        grant_printer_role(
            db_session, maker, build_printer(db_session, name="Gone", trashed=True)
        )

        body = self._read(client, auth_headers)

        assert body["printer_count"] == 0
        assert {
            "user_id": maker.id,
            "collections": 0,
            "printers": 0,
        } in body["users"]


class TestCollections:
    def _read(
        self, client: TestClient, headers: dict[str, str], user: User, **params
    ) -> dict:
        response = client.get(
            f"/api/v1/admin/users/{user.id}/collections", headers=headers, params=params
        )
        assert response.status_code == 200, response.text
        return response.json()

    def test_names_each_collection_by_its_ancestry(
        self, client: TestClient, db_session: Session, auth_headers: dict[str, str]
    ) -> None:
        maker = build_user(db_session, "maker")
        prototypes = build_collection(db_session, "Prototypes")
        drone = build_collection(db_session, "Drone", parent=prototypes)
        grant_collection_role(db_session, maker, drone, CollectionRole.ADMIN)

        body = self._read(client, auth_headers, maker)

        assert body == {
            "items": [
                {
                    "collection_id": drone.id,
                    "name": "Drone",
                    "display_path": "Prototypes/Drone",
                    "role": "admin",
                    "include_descendants": True,
                    "model_count": 0,
                }
            ],
            "next_cursor": None,
        }

    @pytest.mark.parametrize(
        ("include_descendants", "count"),
        [pytest.param(True, 3, id="subtree"), pytest.param(False, 1, id="direct-only")],
    )
    def test_counts_the_models_the_grant_opens(
        self,
        client: TestClient,
        db_session: Session,
        auth_headers: dict[str, str],
        include_descendants: bool,
        count: int,
    ) -> None:
        maker = build_user(db_session, "maker")
        parts = build_collection(db_session, "Parts")
        brackets = build_collection(db_session, "Brackets", parent=parts)
        build_model(db_session, "Clip", collection=parts)
        build_model(db_session, "Left", collection=brackets)
        build_model(db_session, "Right", collection=brackets)
        build_model(db_session, "Discarded", collection=parts, trashed=True)
        grant_collection_role(
            db_session, maker, parts, include_descendants=include_descendants
        )

        [item] = self._read(client, auth_headers, maker)["items"]

        assert item["model_count"] == count
        assert item["include_descendants"] is include_descendants

    def test_leaves_out_a_collection_in_the_trash(
        self, client: TestClient, db_session: Session, auth_headers: dict[str, str]
    ) -> None:
        maker = build_user(db_session, "maker")
        grant_collection_role(
            db_session, maker, build_collection(db_session, "Old", trashed=True)
        )

        assert self._read(client, auth_headers, maker)["items"] == []

    def test_leaves_out_what_another_person_was_given(
        self, client: TestClient, db_session: Session, auth_headers: dict[str, str]
    ) -> None:
        maker = build_user(db_session, "maker")
        other = build_user(db_session, "other")
        grant_collection_role(db_session, other, build_collection(db_session, "Parts"))

        assert self._read(client, auth_headers, maker)["items"] == []

    def test_pages_by_name_without_repeating_a_collection(
        self, client: TestClient, db_session: Session, auth_headers: dict[str, str]
    ) -> None:
        maker = build_user(db_session, "maker")
        for name in ("Delta", "alpha", "Charlie", "bravo", "Echo"):
            grant_collection_role(db_session, maker, build_collection(db_session, name))

        first = self._read(client, auth_headers, maker, limit=2)
        second = self._read(
            client, auth_headers, maker, limit=2, cursor=first["next_cursor"]
        )
        third = self._read(
            client, auth_headers, maker, limit=2, cursor=second["next_cursor"]
        )

        pages = [first, second, third]
        assert [[item["name"] for item in page["items"]] for page in pages] == [
            ["alpha", "bravo"],
            ["Charlie", "Delta"],
            ["Echo"],
        ]
        assert third["next_cursor"] is None

    @pytest.mark.parametrize(
        "cursor",
        [
            pytest.param("not-a-cursor", id="not-encoded"),
            pytest.param(_cursor(["alpha", True]), id="boolean-id"),
            pytest.param(_cursor(["alpha", None]), id="missing-id"),
            pytest.param(_cursor([1, 2]), id="numeric-name"),
            pytest.param(_cursor({"alpha": 1}), id="not-a-pair"),
        ],
    )
    def test_refuses_a_malformed_cursor(
        self,
        client: TestClient,
        db_session: Session,
        auth_headers: dict[str, str],
        cursor: str,
    ) -> None:
        maker = build_user(db_session, "maker")

        response = client.get(
            f"/api/v1/admin/users/{maker.id}/collections",
            headers=auth_headers,
            params={"cursor": cursor},
        )

        assert response.status_code == 400
        assert response.json()["detail"] == "collection_cursor_invalid"

    def test_keeps_the_query_shape_as_grants_grow(
        self,
        client: TestClient,
        db_session: Session,
        auth_headers: dict[str, str],
        sql_statements: StatementLog,
    ) -> None:
        maker = build_user(db_session, "maker")

        url = f"/api/v1/admin/users/{maker.id}/collections"

        def share(prefix: str, amount: int) -> None:
            for index in range(amount):
                collection = build_collection(db_session, f"{prefix} {index}")
                build_model(
                    db_session, f"{prefix} model {index}", collection=collection
                )
                grant_collection_role(db_session, maker, collection)

        def measure() -> tuple[int, int]:
            db_session.expire_all()
            with sql_statements.recording():
                response = client.get(url, headers=auth_headers, params={"limit": 5})
            assert response.status_code == 200
            return sql_statements.count, sql_statements.max_bound_parameters

        share("First", 6)
        measure()
        small = measure()
        share("Second", 54)

        assert measure() == small


class TestGrantCollections:
    def test_shares_several_collections_at_once(
        self, client: TestClient, db_session: Session, auth_headers: dict[str, str]
    ) -> None:
        maker = build_user(db_session, "maker")
        parts = build_collection(db_session, "Parts")
        minis = build_collection(db_session, "Minis")

        response = client.post(
            f"/api/v1/admin/users/{maker.id}/collections",
            headers=auth_headers,
            json={
                "collection_ids": [parts.id, minis.id],
                "role": "edit",
                "include_descendants": False,
            },
        )

        assert response.status_code == 204
        assert _grants(db_session, maker) == {
            parts.id: (CollectionRole.EDIT, False),
            minis.id: (CollectionRole.EDIT, False),
        }

    def test_replaces_a_role_the_person_already_had(
        self, client: TestClient, db_session: Session, auth_headers: dict[str, str]
    ) -> None:
        maker = build_user(db_session, "maker")
        parts = build_collection(db_session, "Parts")
        grant_collection_role(db_session, maker, parts, include_descendants=False)

        response = client.post(
            f"/api/v1/admin/users/{maker.id}/collections",
            headers=auth_headers,
            json={"collection_ids": [parts.id, parts.id], "role": "admin"},
        )

        assert response.status_code == 204
        assert _grants(db_session, maker) == {parts.id: (CollectionRole.ADMIN, True)}

    def test_leaves_every_other_grant_alone(
        self, client: TestClient, db_session: Session, auth_headers: dict[str, str]
    ) -> None:
        maker = build_user(db_session, "maker")
        colleague = build_user(db_session, "colleague")
        parts = build_collection(db_session, "Parts")
        minis = build_collection(db_session, "Minis")
        grant_collection_role(db_session, maker, minis)
        grant_collection_role(db_session, colleague, parts)

        response = client.post(
            f"/api/v1/admin/users/{maker.id}/collections",
            headers=auth_headers,
            json={"collection_ids": [parts.id], "role": "admin"},
        )

        assert response.status_code == 204
        assert _grants(db_session, maker) == {
            parts.id: (CollectionRole.ADMIN, True),
            minis.id: (CollectionRole.VIEW, True),
        }
        assert _grants(db_session, colleague) == {parts.id: (CollectionRole.VIEW, True)}

    def test_shares_nothing_when_one_collection_is_gone(
        self, client: TestClient, db_session: Session, auth_headers: dict[str, str]
    ) -> None:
        maker = build_user(db_session, "maker")
        parts = build_collection(db_session, "Parts")
        gone = build_collection(db_session, "Gone", trashed=True)

        response = client.post(
            f"/api/v1/admin/users/{maker.id}/collections",
            headers=auth_headers,
            json={"collection_ids": [parts.id, gone.id], "role": "view"},
        )

        assert response.status_code == 404
        assert response.json()["detail"] == "collection_not_found"
        assert _grants(db_session, maker) == {}

    @pytest.mark.parametrize(
        "payload",
        [
            pytest.param({"collection_ids": [], "role": "view"}, id="empty"),
            pytest.param({"collection_ids": [1], "role": "owner"}, id="unknown-role"),
            pytest.param(
                {"collection_ids": list(range(501)), "role": "view"}, id="too-many"
            ),
        ],
    )
    def test_refuses_an_invalid_request(
        self,
        client: TestClient,
        db_session: Session,
        auth_headers: dict[str, str],
        payload: dict,
    ) -> None:
        maker = build_user(db_session, "maker")

        response = client.post(
            f"/api/v1/admin/users/{maker.id}/collections",
            headers=auth_headers,
            json=payload,
        )

        assert response.status_code == 422


class TestPrinters:
    def test_lists_every_printer_with_the_access_held_on_it(
        self, client: TestClient, db_session: Session, auth_headers: dict[str, str]
    ) -> None:
        maker = build_user(db_session, "maker")
        voron = build_printer(db_session, name="Voron", group="Workshop")
        bambu = build_printer(db_session, name="Bambu")
        prusa = build_printer(db_session, name="Prusa")
        build_printer(db_session, name="Gone", trashed=True)
        grant_printer_role(db_session, maker, voron, PrinterRole.CONTROL)
        grant_camera_role(db_session, maker, voron, CameraRole.VIEW)
        grant_camera_role(db_session, maker, prusa, CameraRole.MANAGE)

        response = client.get(
            f"/api/v1/admin/users/{maker.id}/printers", headers=auth_headers
        )

        assert response.status_code == 200
        assert response.json() == [
            {
                "printer_id": bambu.id,
                "name": "Bambu",
                "group": None,
                "role": None,
                "camera_role": None,
            },
            {
                "printer_id": prusa.id,
                "name": "Prusa",
                "group": None,
                "role": None,
                "camera_role": "manage",
            },
            {
                "printer_id": voron.id,
                "name": "Voron",
                "group": "Workshop",
                "role": "control",
                "camera_role": "view",
            },
        ]

    def test_leaves_out_what_another_person_holds(
        self, client: TestClient, db_session: Session, auth_headers: dict[str, str]
    ) -> None:
        maker = build_user(db_session, "maker")
        other = build_user(db_session, "other")
        voron = build_printer(db_session, name="Voron")
        grant_printer_role(db_session, other, voron, PrinterRole.ADMIN)

        [row] = client.get(
            f"/api/v1/admin/users/{maker.id}/printers", headers=auth_headers
        ).json()

        assert row["role"] is None
