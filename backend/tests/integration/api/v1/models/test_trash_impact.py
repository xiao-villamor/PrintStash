"""What a trash confirmation can say about the Multipart Models that lose a piece.

A set keeps a reference to a trashed Model and gets it back on restore, so the reader
is told which sets change and how many pieces stay usable before confirming. The answer
stops at what the reader can already see: a private set, or a private Model asked about
by its id, leaves no trace in it.
"""

from __future__ import annotations

from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session

from app.db.models import FileType
from tests.factories import (
    bearer,
    build_collection,
    build_file,
    build_model,
    build_multipart_model,
    build_user,
    grant_collection_role,
)
from tests.factories.manufacturing import (
    build_multipart_model_choice,
    build_multipart_part,
    build_multipart_set,
)

IMPACT = "/api/v1/models/batch/trash-impact"


def impact(client: TestClient, headers: dict[str, str], **asked: list[int]) -> Any:
    response = client.post(IMPACT, headers=headers, json=asked)
    assert response.status_code == 200, response.text
    return response.json()["multipart_models"]


class TestTrashImpact:
    def test_names_the_sets_that_lose_a_piece(
        self, client: TestClient, db_session: Session, auth_headers
    ) -> None:
        base, lid = build_model(db_session, "Base"), build_model(db_session, "Lid")
        box = build_multipart_set(db_session, "Box", base, lid)
        build_multipart_set(db_session, "Unrelated", lid)

        assert impact(client, auth_headers, model_ids=[base.id]) == [
            {
                "id": box.id,
                "name": "Box",
                "part_count": 2,
                "available_part_count": 2,
                "remaining_part_count": 1,
            }
        ]

    def test_keeps_a_piece_that_has_another_choice(
        self, client: TestClient, db_session: Session, auth_headers
    ) -> None:
        kept, removed = build_model(db_session), build_model(db_session)
        part = build_multipart_part(db_session, build_multipart_model(db_session))
        build_multipart_model_choice(db_session, part, kept, sort_order=0)
        build_multipart_model_choice(db_session, part, removed, sort_order=1)

        [found] = impact(client, auth_headers, model_ids=[removed.id])

        assert (found["available_part_count"], found["remaining_part_count"]) == (1, 1)

    def test_counts_only_the_piece_that_used_the_source_file(
        self, client: TestClient, db_session: Session, auth_headers
    ) -> None:
        model = build_model(db_session)
        left = build_file(db_session, model, file_type=FileType.STL)
        right = build_file(db_session, model, file_type=FileType.STL)
        pair = build_multipart_model(db_session, "Pair")
        build_multipart_model_choice(
            db_session,
            build_multipart_part(db_session, pair, "Left"),
            model,
            source_file_id=left.id,
        )
        build_multipart_model_choice(
            db_session,
            build_multipart_part(db_session, pair, "Right", sort_order=1),
            model,
            source_file_id=right.id,
        )

        [found] = impact(client, auth_headers, source_file_ids=[left.id])

        assert (found["name"], found["remaining_part_count"]) == ("Pair", 1)

    def test_leaves_out_a_set_already_in_the_trash(
        self, client: TestClient, db_session: Session, auth_headers
    ) -> None:
        model = build_model(db_session)
        gone = build_multipart_model(db_session, trashed=True)
        build_multipart_model_choice(
            db_session, build_multipart_part(db_session, gone), model
        )

        assert impact(client, auth_headers, model_ids=[model.id]) == []

    @pytest.mark.parametrize("private", ["set", "model"])
    def test_reveals_nothing_private(
        self, client: TestClient, db_session: Session, private: str
    ) -> None:
        shelves = {
            "shared": build_collection(db_session, "Shared"),
            "closed": build_collection(db_session, "Closed"),
        }
        reader = build_user(db_session)
        grant_collection_role(db_session, reader, shelves["shared"])
        model = build_model(
            db_session,
            collection=shelves["closed" if private == "model" else "shared"],
        )
        build_multipart_set(
            db_session,
            "Secret",
            model,
            collection=shelves["closed" if private == "set" else "shared"],
        )

        assert impact(client, bearer(reader), model_ids=[model.id]) == []

    def test_a_restored_model_fills_its_piece_again(
        self, client: TestClient, db_session: Session, auth_headers
    ) -> None:
        base, lid = build_model(db_session, "Base"), build_model(db_session, "Lid")
        build_multipart_set(db_session, "Box", base, lid)
        deleted = client.delete(f"/api/v1/models/{base.id}", headers=auth_headers)
        assert deleted.status_code == 204, deleted.text
        restored = client.post(
            f"/api/v1/models/{base.id}/restore", headers=auth_headers
        )
        assert restored.status_code == 200, restored.text

        [found] = impact(client, auth_headers, model_ids=[lid.id])

        assert (found["available_part_count"], found["remaining_part_count"]) == (2, 1)

    def test_rejects_an_unauthenticated_caller(self, client: TestClient) -> None:
        assert client.post(IMPACT, json={"model_ids": [1]}).status_code == 401
