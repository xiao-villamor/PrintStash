"""Restoring many Models in one request, as the undo of a batch delete does.

The undo used to send one restore per Model. It now sends one request per block, so
the block has to keep what separate requests gave for free: a Model that cannot come
back is reported on its own, under the reason a single restore gives, and the others
are restored. This is the opposite of the other batches, which refuse as a whole.

The answer can also be lost after the commit. The same request must then be safe to
send again: Models that are already live count as restored and nothing about them moves.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator

import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session, col, select

from app.db.models import (
    AuditLog,
    CollectionRole,
    ExternalLibraryTombstone,
    Model,
    SearchProjectionRequest,
)
from app.db.projections import bind_content_projection
from app.modules.administration.audit import install_audit_listeners
from app.modules.library.commands import batch_restore_models
from app.modules.search.projection import LibraryProjection
from app.schemas.models import ModelBatchRestore
from tests.factories import build_collection, build_file, build_model
from tests.fakes.sqlite_work import query_plans

RESTORE = "/api/v1/models/batch/restore"
DELETE = "/api/v1/models/batch/delete"
MAX_BATCH = 500


@pytest.fixture
def searchable() -> Iterator[None]:
    previous = bind_content_projection(LibraryProjection())
    yield
    bind_content_projection(previous)


@pytest.fixture
def trashed(db_session: Session) -> Callable[..., Model]:
    def build(name: str = "Bracket", **overrides) -> Model:
        return build_model(db_session, name, trashed=True, **overrides)

    return build


@pytest.fixture
def linked(db_session: Session, make_external_library, tmp_path):
    source = make_external_library(tmp_path)

    def build(key: str) -> Model:
        model = build_model(db_session, key)
        build_file(
            db_session,
            model,
            external=True,
            external_library_id=source.id,
            source_key=key,
        )
        return model

    return build


def _restore(client: TestClient, headers: dict[str, str], *model_ids: int | None):
    return client.post(RESTORE, headers=headers, json={"model_ids": list(model_ids)})


def _browse_revision(client: TestClient, headers: dict[str, str]) -> str:
    response = client.get("/api/v1/models/browse/revision", headers=headers)
    return response.json()["browse_revision"]


def _single_refusal(client: TestClient, headers: dict[str, str], model_id: int) -> str:
    response = client.post(f"/api/v1/models/{model_id}/restore", headers=headers)
    assert response.status_code in {403, 404}, response.text
    return response.json()["detail"]


class TestBatchRestore:
    def test_brings_every_named_model_back(
        self, client: TestClient, db_session: Session, auth_headers, trashed
    ) -> None:
        models = [trashed(f"Part {n}") for n in range(3)]

        response = _restore(client, auth_headers, *(model.id for model in models))

        assert response.status_code == 200, response.text
        db_session.expire_all()
        assert [model.deleted_at for model in models] == [None, None, None]

    def test_reports_each_model_once_in_the_order_asked(
        self, client: TestClient, auth_headers, trashed
    ) -> None:
        first, second = trashed("First"), trashed("Second")

        response = _restore(client, auth_headers, second.id, first.id, second.id)

        assert response.json() == {
            "succeeded_ids": [second.id, first.id],
            "failed": [],
            "succeeded_count": 2,
            "failed_count": 0,
        }

    def test_undoes_a_batch_delete(
        self, client: TestClient, auth_headers, make_model
    ) -> None:
        ids = [make_model("One").id, make_model("Two").id]
        client.post(DELETE, headers=auth_headers, json={"model_ids": ids})

        _restore(client, auth_headers, *ids)

        listed = client.get("/api/v1/models", headers=auth_headers).json()
        assert {item["id"] for item in listed} == set(ids)

    def test_a_missing_model_leaves_the_others_restored(
        self, client: TestClient, db_session: Session, auth_headers, trashed
    ) -> None:
        before, after = trashed("Before"), trashed("After")

        response = _restore(client, auth_headers, before.id, 999_999, after.id)

        assert response.status_code == 200, response.text
        assert response.json()["succeeded_ids"] == [before.id, after.id]
        assert response.json()["failed"] == [
            {
                "model_id": 999_999,
                "reason": _single_refusal(client, auth_headers, 999_999),
            }
        ]
        db_session.expire_all()
        assert (before.deleted_at, after.deleted_at) == (None, None)

    def test_a_model_a_purge_owns_leaves_the_others_restored(
        self, client: TestClient, db_session: Session, auth_headers, trashed
    ) -> None:
        before, after = trashed("Before"), trashed("After")
        purging = trashed("Purging", purge_token="claimed")

        response = _restore(client, auth_headers, before.id, purging.id, after.id)

        assert response.json()["succeeded_ids"] == [before.id, after.id]
        assert response.json()["failed"] == [
            {"model_id": purging.id, "reason": "storage_cleanup_blocked"}
        ]
        db_session.expire_all()
        assert purging.deleted_at is not None
        assert (before.deleted_at, after.deleted_at) == (None, None)

    def test_checks_the_folder_each_model_returns_to(
        self,
        client: TestClient,
        db_session: Session,
        make_user,
        headers_for,
        grant_role,
        trashed,
    ) -> None:
        editor = make_user("restorer")
        editable = build_collection(db_session, "Editable")
        viewable = build_collection(db_session, "Viewable")
        gone = build_collection(db_session, "Gone", trashed=True)
        for folder, role in (
            (editable, CollectionRole.EDIT),
            (viewable, CollectionRole.VIEW),
            (gone, CollectionRole.EDIT),
        ):
            grant_role(editor, folder, role)
        allowed = trashed("Allowed", collection=editable)
        denied = trashed("Denied", collection=viewable)
        to_root = trashed("To root", collection=gone)
        headers = headers_for(editor)

        response = _restore(client, headers, denied.id, allowed.id, to_root.id)

        assert response.json()["succeeded_ids"] == [allowed.id]
        reasons = {
            item["model_id"]: item["reason"] for item in response.json()["failed"]
        }
        assert reasons == {
            denied.id: "collection_permission_denied",
            to_root.id: "root_collection_admin_required",
        }
        assert reasons == {id: _single_refusal(client, headers, id) for id in reasons}
        db_session.expire_all()
        assert allowed.deleted_at is None
        assert denied.deleted_at is not None
        assert (to_root.deleted_at is None, to_root.collection_id) == (False, gone.id)

    def test_returns_to_the_root_when_its_folder_was_deleted(
        self, client: TestClient, db_session: Session, auth_headers, trashed
    ) -> None:
        kept = build_collection(db_session, "Kept")
        gone = build_collection(db_session, "Gone", trashed=True)
        home, homeless = trashed("Home", collection=kept), trashed(collection=gone)

        _restore(client, auth_headers, home.id, homeless.id)

        db_session.expire_all()
        assert (home.collection_id, homeless.collection_id) == (kept.id, None)

    def test_repeating_the_request_changes_nothing(
        self, client: TestClient, db_session: Session, auth_headers, trashed
    ) -> None:
        install_audit_listeners()
        ids = [trashed("One").id, trashed("Two").id]
        first = _restore(client, auth_headers, *ids).json()
        db_session.expire_all()
        restored = [
            db_session.get_one(Model, id).model_dump(exclude={"created_at"})
            for id in ids
        ]
        revision = _browse_revision(client, auth_headers)
        audited = len(db_session.exec(select(AuditLog.id)).all())

        second = _restore(client, auth_headers, *ids)

        assert (second.status_code, second.json()) == (200, first)
        db_session.expire_all()
        assert restored == [
            db_session.get_one(Model, id).model_dump(exclude={"created_at"})
            for id in ids
        ]
        assert _browse_revision(client, auth_headers) == revision
        assert len(db_session.exec(select(AuditLog.id)).all()) == audited

    def test_audits_one_restore_for_each_model(
        self, client: TestClient, db_session: Session, auth_headers, trashed
    ) -> None:
        install_audit_listeners()
        single, *several = [trashed(f"Audited {n}") for n in range(3)]
        client.post(f"/api/v1/models/{single.id}/restore", headers=auth_headers)

        _restore(client, auth_headers, *(model.id for model in several))

        rows = {
            row.resource_id: row
            for row in db_session.exec(
                select(AuditLog).where(
                    AuditLog.resource_type == "models", AuditLog.action == "restore"
                )
            )
        }
        assert set(rows) == {model.id for model in (single, *several)}
        assert len({row.actor_id for row in rows.values()}) == 1

    @pytest.mark.usefixtures("searchable")
    def test_asks_search_to_read_each_restored_model(
        self, client: TestClient, db_session: Session, auth_headers, trashed
    ) -> None:
        restored = [trashed("One"), trashed("Two")]
        purging = trashed("Purging", purge_token="claimed")

        _restore(client, auth_headers, purging.id, *(model.id for model in restored))

        requested = db_session.exec(
            select(SearchProjectionRequest.source_id).where(
                SearchProjectionRequest.source_kind == "model"
            )
        ).all()
        assert set(requested) == {model.id for model in restored}

    def test_moves_the_library_revision(
        self, client: TestClient, auth_headers, trashed
    ) -> None:
        model = trashed()
        before = _browse_revision(client, auth_headers)

        _restore(client, auth_headers, model.id)

        assert _browse_revision(client, auth_headers) != before

    def test_lets_linked_sources_be_found_again(
        self, client: TestClient, db_session: Session, auth_headers, linked
    ) -> None:
        restored, left = linked("restored.stl"), linked("left.stl")
        client.post(
            DELETE, headers=auth_headers, json={"model_ids": [restored.id, left.id]}
        )
        left.purge_token = "claimed"
        db_session.add(left)
        db_session.commit()

        _restore(client, auth_headers, restored.id, left.id)

        suppressed = db_session.exec(
            select(ExternalLibraryTombstone.source_key).where(
                col(ExternalLibraryTombstone.cleared_at).is_(None)
            )
        ).all()
        assert suppressed == ["left.stl"]

    def test_restores_nothing_when_the_commit_fails(
        self, db_session: Session, make_user, trashed, monkeypatch
    ) -> None:
        actor = make_user(superuser=True)
        ids = [trashed("One").id, trashed("Two").id]

        def fail_commit() -> None:
            raise OSError("commit unavailable")

        with monkeypatch.context() as patched:
            patched.setattr(db_session, "commit", fail_commit)
            with pytest.raises(OSError, match="commit unavailable"):
                batch_restore_models(
                    ModelBatchRestore(model_ids=ids), actor, db_session
                )

        db_session.expire_all()
        live = select(Model.id).where(col(Model.deleted_at).is_(None))
        assert set(ids).isdisjoint(db_session.exec(live).all())

    @pytest.mark.usefixtures("searchable")
    def test_statement_count_does_not_grow_with_the_models(
        self,
        client: TestClient,
        db_session: Session,
        auth_headers,
        linked,
        sql_statements,
    ) -> None:
        install_audit_listeners()
        models = [linked(f"part-{n}.stl") for n in range(42)]
        client.post(
            DELETE,
            headers=auth_headers,
            json={"model_ids": [model.id for model in models]},
        )

        def statements(*ids: int | None) -> int:
            with sql_statements.recording():
                response = _restore(client, auth_headers, *ids)
            assert response.json()["succeeded_count"] == len(ids), response.text
            return sql_statements.count

        assert statements(*(model.id for model in models[2:])) == statements(
            *(model.id for model in models[:2])
        )

    @pytest.mark.usefixtures("no_planner_statistics")
    def test_finds_linked_sources_from_the_restored_models(
        self, client: TestClient, db_session: Session, auth_headers, linked
    ) -> None:
        ids = [linked(f"part-{n}.stl").id for n in range(10)]
        client.post(DELETE, headers=auth_headers, json={"model_ids": ids})

        with query_plans(db_session) as plans:
            _restore(client, auth_headers, *ids)

        [files] = [
            plan
            for plan in plans
            if "(model_id=? AND deleted_at=?)" in plan and "files" in plan
        ]
        [tombstones] = [plan for plan in plans if "external_library_tombstones" in plan]
        assert files.startswith("SEARCH files")
        assert "(library_id=? AND source_key=?)" in tombstones

    def test_rejects_an_unauthenticated_caller(
        self, client: TestClient, db_session: Session, trashed
    ) -> None:
        model = trashed()

        response = _restore(client, {}, model.id)

        assert response.status_code == 401, response.text
        db_session.refresh(model)
        assert model.deleted_at is not None

    @pytest.mark.parametrize(
        "size",
        [pytest.param(0, id="empty"), pytest.param(MAX_BATCH + 1, id="past-cap")],
    )
    def test_rejects_a_batch_outside_the_limits(
        self, client: TestClient, auth_headers, size: int
    ) -> None:
        response = _restore(client, auth_headers, *range(1, size + 1))

        assert response.status_code == 422, response.text
