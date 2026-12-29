"""API tests for /admin — user management, resource GC/restore, audit log.

No existing test file for this module before this session (audit noted 64%
coverage on user/role management error branches, 165-220).
"""

from __future__ import annotations

import threading
import time
from datetime import timedelta

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from sqlmodel import Session, SQLModel, create_engine, select

from app.api.v1 import admin as admin_api
from app.core.time import utcnow
from app.db.models import (
    AuditLog,
    Collection,
    File,
    FileType,
    InboxItem,
    InboxItemState,
    Model,
    PrintJob,
    PrintJobState,
    PrintPhoto,
    Tag,
    User,
)
from app.db.models.attempt_receipts import AttemptSettlement
from app.db.models.production_attempts import MaterialExtractionState
from app.modules.administration.audit import install_audit_listeners
from app.modules.identity.auth import create_access_token
from app.modules.printing import production_attempts
from app.modules.storage.storage_backend.runtime import get_backend
from app.schemas.auth import UserUpdate
from tests.factories import (
    a_gcode_artifact,
    build_collection,
    build_file,
    build_inbox_item,
    build_model,
    build_printer,
    build_stored_print_photo,
    build_user,
    store_owned_bytes,
)
from tests.factories.library_scale import build_library_at_scale
from tests.factories.printers import build_print_job


def _headers(user: User) -> dict[str, str]:
    scope = "admin" if user.is_superuser else "write"
    token = create_access_token(user.id, user.username, scope=scope)
    return {"Authorization": f"Bearer {token}"}


class TestRequireSuperuser:
    def test_non_superuser_blocked(
        self, client: TestClient, db_session: Session
    ) -> None:
        user = build_user(db_session, "regular")
        resp = client.get("/api/v1/admin/users", headers=_headers(user))
        assert resp.status_code == 403
        assert resp.json()["detail"] == "admin_required"


class TestListUsers:
    def test_list_excludes_deleted(
        self, client: TestClient, db_session: Session
    ) -> None:
        admin = build_user(db_session, "admin1", superuser=True)
        gone = build_user(db_session, "gone")
        gone.deleted_at = utcnow()
        db_session.add(gone)
        db_session.commit()

        resp = client.get("/api/v1/admin/users", headers=_headers(admin))
        assert resp.status_code == 200
        usernames = {u["username"] for u in resp.json()}
        assert "admin1" in usernames
        assert "gone" not in usernames


class TestCreateUser:
    def test_create_duplicate_username_conflict(
        self, client: TestClient, db_session: Session
    ) -> None:
        admin = build_user(db_session, "admin2", superuser=True)
        payload = {"username": "dupe", "password": "Password123"}
        first = client.post(
            "/api/v1/admin/users", json=payload, headers=_headers(admin)
        )
        assert first.status_code == 201
        second = client.post(
            "/api/v1/admin/users", json=payload, headers=_headers(admin)
        )
        assert second.status_code == 409
        assert second.json()["detail"] == "user_already_exists"

    def test_create_user_success_not_superuser(
        self, client: TestClient, db_session: Session
    ) -> None:
        admin = build_user(db_session, "admin3", superuser=True)
        resp = client.post(
            "/api/v1/admin/users",
            json={"username": "newbie", "password": "Password123"},
            headers=_headers(admin),
        )
        assert resp.status_code == 201
        body = resp.json()
        assert body["is_superuser"] is False
        assert body["is_active"] is True


class TestUpdateUser:
    def test_update_not_found(self, client: TestClient, db_session: Session) -> None:
        admin = build_user(db_session, "admin4", superuser=True)
        resp = client.patch(
            "/api/v1/admin/users/999",
            json={"email": "x@x.com"},
            headers=_headers(admin),
        )
        assert resp.status_code == 404
        assert resp.json()["detail"] == "user_not_found"

    def test_update_deleted_user_404(
        self, client: TestClient, db_session: Session
    ) -> None:
        admin = build_user(db_session, "admin5", superuser=True)
        target = build_user(db_session, "deleted-target")
        target.deleted_at = utcnow()
        db_session.add(target)
        db_session.commit()

        resp = client.patch(
            f"/api/v1/admin/users/{target.id}",
            json={"email": "x@x.com"},
            headers=_headers(admin),
        )
        assert resp.status_code == 404

    def test_demote_last_superuser_blocked(
        self, client: TestClient, db_session: Session
    ) -> None:
        admin = build_user(db_session, "sole-admin", superuser=True)
        resp = client.patch(
            f"/api/v1/admin/users/{admin.id}",
            json={"is_superuser": False},
            headers=_headers(admin),
        )
        assert resp.status_code == 400
        assert resp.json()["detail"] == "last_superuser_required"

    def test_deactivate_last_superuser_blocked(
        self, client: TestClient, db_session: Session
    ) -> None:
        admin = build_user(db_session, "sole-admin-2", superuser=True)
        resp = client.patch(
            f"/api/v1/admin/users/{admin.id}",
            json={"is_active": False},
            headers=_headers(admin),
        )
        assert resp.status_code == 400
        assert resp.json()["detail"] == "last_superuser_required"

    def test_demote_superuser_allowed_when_another_remains(
        self, client: TestClient, db_session: Session
    ) -> None:
        admin1 = build_user(db_session, "admin-a", superuser=True)
        admin2 = build_user(db_session, "admin-b", superuser=True)
        resp = client.patch(
            f"/api/v1/admin/users/{admin1.id}",
            json={"is_superuser": False},
            headers=_headers(admin2),
        )
        assert resp.status_code == 200
        assert resp.json()["is_superuser"] is False

    def test_update_writes_every_field_in_the_patch(
        self, client: TestClient, db_session: Session
    ) -> None:
        admin = build_user(db_session, "admin-c", superuser=True)
        other = build_user(db_session, "plain-user")
        resp = client.patch(
            f"/api/v1/admin/users/{other.id}",
            json={"email": "user@example.com", "is_superuser": True, "is_active": True},
            headers=_headers(admin),
        )
        assert resp.status_code == 200
        body = resp.json()
        assert body["email"] == "user@example.com"
        assert body["is_superuser"] is True

    def test_update_non_superuser_not_locked_out(
        self, client: TestClient, db_session: Session
    ) -> None:
        # Guard only fires for users who ARE currently superuser+active.
        admin = build_user(db_session, "admin-d", superuser=True)
        plain = build_user(db_session, "plain-2")
        resp = client.patch(
            f"/api/v1/admin/users/{plain.id}",
            json={"is_active": False},
            headers=_headers(admin),
        )
        assert resp.status_code == 200
        assert resp.json()["is_active"] is False

    def test_allows_an_edit_that_leaves_a_superuser_a_superuser(
        self, client: TestClient, db_session: Session
    ) -> None:
        admin = build_user(db_session, "admin-still-super", superuser=True)

        response = client.patch(
            f"/api/v1/admin/users/{admin.id}",
            headers=_headers(admin),
            json={"is_superuser": True, "is_active": True},
        )

        # The last-superuser guard only fires on an edit that would remove the
        # last one; re-affirming the flags must not trip it.
        assert response.status_code == 200, response.text
        assert response.json()["is_superuser"] is True


class TestResetPassword:
    def test_reset_password_not_found(
        self, client: TestClient, db_session: Session
    ) -> None:
        admin = build_user(db_session, "admin-e", superuser=True)
        resp = client.post(
            "/api/v1/admin/users/999/password",
            json={"password": "NewPassword123"},
            headers=_headers(admin),
        )
        assert resp.status_code == 404

    def test_reset_password_success(
        self, client: TestClient, db_session: Session
    ) -> None:
        admin = build_user(db_session, "admin-f", superuser=True)
        target = build_user(db_session, "reset-me")
        resp = client.post(
            f"/api/v1/admin/users/{target.id}/password",
            json={"password": "NewPassword123"},
            headers=_headers(admin),
        )
        assert resp.status_code == 200

    def test_reset_password_lets_the_user_sign_in_with_the_new_one(
        self, client: TestClient, db_session: Session
    ) -> None:
        admin = build_user(db_session, "admin-reset-login", superuser=True)
        target = build_user(db_session, "reset-then-login")
        client.post(
            f"/api/v1/admin/users/{target.id}/password",
            json={"password": "NewPassword123"},
            headers=_headers(admin),
        )

        relogin = client.post(
            "/api/v1/auth/login",
            json={"username": "reset-then-login", "password": "NewPassword123"},
        )

        assert relogin.status_code == 200, relogin.text

    def test_reset_password_invalidates_every_token_already_issued(
        self, client: TestClient, db_session: Session
    ) -> None:
        admin = build_user(db_session, "admin-reset-sessions", superuser=True)
        target = build_user(db_session, "reset-sessions")
        login = client.post(
            "/api/v1/auth/login",
            json={"username": "reset-sessions", "password": "Password123"},
        ).json()

        response = client.post(
            f"/api/v1/admin/users/{target.id}/password",
            json={"password": "NewPassword123"},
            headers=_headers(admin),
        )

        assert response.status_code == 200
        assert (
            client.get(
                "/api/v1/auth/me",
                headers={"Authorization": f"Bearer {login['access_token']}"},
            ).status_code
            == 401
        )
        assert (
            client.post(
                "/api/v1/auth/refresh",
                json={"refresh_token": login["refresh_token"]},
            ).status_code
            == 401
        )
        assert (
            client.post(
                "/api/v1/auth/login",
                json={
                    "username": "reset-sessions",
                    "password": "NewPassword123",
                },
            ).status_code
            == 200
        )


class TestDeactivateUser:
    def test_deactivate_not_found(
        self, client: TestClient, db_session: Session
    ) -> None:
        admin = build_user(db_session, "admin-g", superuser=True)
        resp = client.delete("/api/v1/admin/users/999", headers=_headers(admin))
        assert resp.status_code == 404

    def test_deactivate_already_deleted_404(
        self, client: TestClient, db_session: Session
    ) -> None:
        admin = build_user(db_session, "admin-h", superuser=True)
        target = build_user(db_session, "already-gone")
        target.deleted_at = utcnow()
        db_session.add(target)
        db_session.commit()
        resp = client.delete(
            f"/api/v1/admin/users/{target.id}", headers=_headers(admin)
        )
        assert resp.status_code == 404

    def test_deactivate_last_superuser_blocked(
        self, client: TestClient, db_session: Session
    ) -> None:
        admin = build_user(db_session, "sole-admin-3", superuser=True)
        resp = client.delete(f"/api/v1/admin/users/{admin.id}", headers=_headers(admin))
        assert resp.status_code == 400
        assert resp.json()["detail"] == "last_superuser_required"

    def test_deactivate_success(self, client: TestClient, db_session: Session) -> None:
        admin = build_user(db_session, "admin-i", superuser=True)
        target = build_user(db_session, "deactivate-me")
        resp = client.delete(
            f"/api/v1/admin/users/{target.id}", headers=_headers(admin)
        )
        assert resp.status_code == 204
        db_session.refresh(target)
        assert target.is_active is False

    @pytest.mark.parametrize("disabled", [False, True])
    def test_remove_hides_account(
        self, client: TestClient, db_session: Session, disabled: bool
    ) -> None:
        admin = build_user(db_session, "admin-remove", superuser=True)
        target = build_user(db_session, "remove-me")
        url = f"/api/v1/admin/users/{target.id}"
        headers = _headers(admin)
        if disabled:
            assert client.delete(url, headers=headers).status_code == 204

        assert client.delete(f"{url}?remove=true", headers=headers).status_code == 204

        rows = client.get("/api/v1/admin/users", headers=headers).json()
        assert target.id not in [row["id"] for row in rows]
        db_session.refresh(target)
        assert not target.is_active
        assert target.deleted_by == admin.id
        assert target.deleted_at is not None
        assert client.delete(f"{url}?remove=true", headers=headers).status_code == 404

    def test_remove_current_account_is_rejected(
        self, client: TestClient, db_session: Session
    ) -> None:
        admin = build_user(db_session, "admin-remove-self", superuser=True)
        build_user(db_session, "other-admin", superuser=True)
        url = f"/api/v1/admin/users/{admin.id}?remove=true"

        response = client.delete(url, headers=_headers(admin))

        assert response.status_code == 400
        assert response.json()["detail"] == "cannot_delete_current_user"

    def test_deactivate_denies_a_later_login(
        self, client: TestClient, db_session: Session
    ) -> None:
        admin = build_user(db_session, "admin-deactivate-login", superuser=True)
        target = build_user(db_session, "deactivated-user")
        client.delete(f"/api/v1/admin/users/{target.id}", headers=_headers(admin))

        denied = client.post(
            "/api/v1/auth/login",
            json={"username": "deactivated-user", "password": "Password123"},
        )

        assert denied.status_code == 401, denied.text

    def test_deactivate_invalidates_every_token_already_issued(
        self, client: TestClient, db_session: Session
    ) -> None:
        admin = build_user(db_session, "admin-deactivate-sessions", superuser=True)
        target = build_user(db_session, "deactivate-sessions")
        login = client.post(
            "/api/v1/auth/login",
            json={"username": target.username, "password": "Password123"},
        ).json()

        response = client.delete(
            f"/api/v1/admin/users/{target.id}", headers=_headers(admin)
        )

        assert response.status_code == 204
        assert (
            client.get(
                "/api/v1/auth/me",
                headers={"Authorization": f"Bearer {login['access_token']}"},
            ).status_code
            == 401
        )
        assert (
            client.post(
                "/api/v1/auth/refresh",
                json={"refresh_token": login["refresh_token"]},
            ).status_code
            == 401
        )
        reactivated = client.patch(
            f"/api/v1/admin/users/{target.id}",
            json={"is_active": True},
            headers=_headers(admin),
        )
        assert reactivated.status_code == 200
        assert (
            client.post(
                "/api/v1/auth/refresh",
                json={"refresh_token": login["refresh_token"]},
            ).status_code
            == 401
        )

    def test_concurrent_admin_lockout_attempts_leave_one_active_superuser(
        self, tmp_path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        engine = create_engine(
            f"sqlite:///{tmp_path / 'admin-race.db'}",
            connect_args={"check_same_thread": False, "timeout": 5},
        )
        SQLModel.metadata.create_all(engine)
        with Session(engine) as session:
            first = build_user(session, "race-admin-a", superuser=True)
            second = build_user(session, "race-admin-b", superuser=True)
            user_ids = [first.id, second.id]

        original_count = admin_api._active_superuser_count  # noqa: SLF001

        def slow_count(session: Session) -> int:
            count = original_count(session)
            time.sleep(0.1)
            return count

        monkeypatch.setattr(admin_api, "_active_superuser_count", slow_count)
        start = threading.Barrier(3)
        outcomes: list[int] = []

        def deactivate(user_id: int) -> None:
            with Session(engine) as session:
                start.wait(timeout=5)
                try:
                    admin_api.update_user(
                        user_id,
                        UserUpdate(is_active=False),
                        session,
                    )
                except HTTPException as exc:
                    outcomes.append(exc.status_code)
                else:
                    outcomes.append(200)

        threads = [
            threading.Thread(target=deactivate, args=(user_id,)) for user_id in user_ids
        ]
        for thread in threads:
            thread.start()
        start.wait(timeout=5)
        for thread in threads:
            thread.join(timeout=10)

        assert sorted(outcomes) == [200, 400]
        with Session(engine) as session:
            assert admin_api._active_superuser_count(session) == 1  # noqa: SLF001


class TestRevisionLifecycle:
    @pytest.mark.parametrize("repeat", [False, True], ids=["live", "already-trashed"])
    def test_repairs_a_missing_recommendation(self, client, db_session, repeat):
        headers = _headers(build_user(db_session, superuser=True))
        model = build_model(db_session)
        previous = build_file(db_session, model, trashed=True, recommended=True)
        other = build_file(db_session, model)
        newest = build_file(db_session, model)
        target = previous if repeat else other

        removed = client.delete(f"/api/v1/admin/files/{target.id}", headers=headers)

        assert removed.status_code == 204, removed.text
        fresh = client.get(f"/api/v1/models/{model.id}", headers=headers)
        assert fresh.status_code == 200, fresh.text
        assert [
            row["id"] for row in fresh.json()["files"] if row["is_recommended"]
        ] == [newest.id]

    def test_promotes_the_newest_live_revision(self, client, db_session):
        headers = _headers(build_user(db_session, superuser=True))
        model = build_model(db_session)
        chosen = build_file(db_session, model, recommended=True)
        newest = build_file(db_session, model, version=7)
        older = build_file(db_session, model, version=4)
        build_file(db_session, model, version=8, trashed=True)
        build_file(db_session, model, version=9, filename="preview.stl")
        neighbour = build_file(db_session, build_model(db_session), recommended=True)

        for _ in range(2):
            removed = client.delete(f"/api/v1/admin/files/{chosen.id}", headers=headers)
            assert removed.status_code == 204, removed.text
            fresh = client.get(f"/api/v1/models/{model.id}", headers=headers)
            assert fresh.status_code == 200, fresh.text
            assert {
                row["id"]: row["is_recommended"]
                for row in fresh.json()["files"]
                if row["file_type"] == "gcode"
            } == {older.id: False, newest.id: True}
        db_session.refresh(chosen)
        assert chosen.deleted_at is not None
        assert chosen.is_recommended is False
        db_session.refresh(neighbour)
        assert neighbour.is_recommended is True

    def test_restores_the_only_revision(self, client, db_session):
        headers = _headers(build_user(db_session, superuser=True))
        model = build_model(db_session)
        only = build_file(db_session, model, recommended=True)
        path = f"/api/v1/models/{model.id}"
        removed = client.delete(f"{path}/files/{only.id}/revision", headers=headers)
        assert removed.status_code == 200, removed.text
        assert removed.json()["files"] == []

        for _ in range(2):
            restored = client.post(
                f"/api/v1/admin/files/{only.id}/restore", headers=headers
            )
            assert restored.status_code == 200, restored.text
            fresh = client.get(path, headers=headers)
            assert fresh.status_code == 200, fresh.text
            assert [
                (row["id"], row["is_recommended"]) for row in fresh.json()["files"]
            ] == [(only.id, True)]

    def test_discards_a_stale_recommendation_on_restore(self, client, db_session):
        headers = _headers(build_user(db_session, superuser=True))
        model = build_model(db_session)
        chosen = build_file(db_session, model, recommended=True)
        previous = build_file(db_session, model, trashed=True)
        previous.is_recommended = True
        db_session.add(previous)
        db_session.commit()

        restored = client.post(
            f"/api/v1/admin/files/{previous.id}/restore", headers=headers
        )

        assert restored.status_code == 200, restored.text
        fresh = client.get(f"/api/v1/models/{model.id}", headers=headers)
        assert fresh.status_code == 200, fresh.text
        assert {row["id"]: row["is_recommended"] for row in fresh.json()["files"]} == {
            chosen.id: True,
            previous.id: False,
        }


class TestAdminDeleteResource:
    def test_unknown_resource_404(
        self, client: TestClient, db_session: Session
    ) -> None:
        admin = build_user(db_session, "admin-j", superuser=True)
        resp = client.delete("/api/v1/admin/bogus/1", headers=_headers(admin))
        assert resp.status_code == 404
        assert resp.json()["detail"] == "resource_not_found"

    def test_unknown_resource_id_404(
        self, client: TestClient, db_session: Session
    ) -> None:
        admin = build_user(db_session, "admin-k", superuser=True)
        resp = client.delete("/api/v1/admin/tags/999", headers=_headers(admin))
        assert resp.status_code == 404
        assert resp.json()["detail"] == "resource_id_not_found"

    def test_soft_delete_tag(self, client: TestClient, db_session: Session) -> None:
        admin = build_user(db_session, "admin-l", superuser=True)
        tag = Tag(name="soft", slug="soft")
        db_session.add(tag)
        db_session.commit()
        db_session.refresh(tag)

        resp = client.delete(f"/api/v1/admin/tags/{tag.id}", headers=_headers(admin))
        assert resp.status_code == 204
        db_session.refresh(tag)
        assert tag.deleted_at is not None

    def test_soft_delete_requests_material_review(
        self, client: TestClient, db_session: Session
    ) -> None:
        admin = build_user(db_session, superuser=True)
        file = build_file(db_session, build_model(db_session), filename="pending.gcode")
        job = build_print_job(
            db_session, file, state=PrintJobState.COMPLETED, source="manual"
        )
        attempt = production_attempts.record(db_session, job)
        assert attempt is not None
        db_session.flush()
        work = db_session.get(AttemptSettlement, attempt.id)
        assert work is not None
        work.due_at = None
        db_session.commit()
        path = f"/api/v1/admin/files/{file.id}"
        denied = client.delete(path, headers=_headers(build_user(db_session)))
        assert denied.status_code == 403
        db_session.expire_all()
        assert attempt.material_extraction_state == MaterialExtractionState.PENDING
        assert work.due_at is None
        response = client.delete(path, headers=_headers(admin))
        assert response.status_code == 204
        db_session.expire_all()
        assert file.deleted_at is not None
        assert attempt.material_extraction_state == MaterialExtractionState.REVIEW
        assert attempt.gcode_material_evidence == {
            "review_reason": "revision_unavailable"
        }
        assert work.due_at is not None

    def test_hard_delete_collection(
        self, client: TestClient, db_session: Session
    ) -> None:
        admin = build_user(db_session, "admin-m", superuser=True)
        col = build_collection(db_session, name="Hard", slug="hard", path="hard")

        col_id = col.id
        resp = client.delete(
            f"/api/v1/admin/collections/{col_id}?hard=true", headers=_headers(admin)
        )
        assert resp.status_code == 204
        db_session.expire_all()
        assert db_session.get(Collection, col_id) is None

    def test_hard_delete_clears_a_dismissed_import_target(
        self, client: TestClient, db_session: Session
    ) -> None:
        """#815: a dismissed import's target used to fail the purge with 500."""
        admin = build_user(db_session, "admin-815", superuser=True)
        parent = build_collection(db_session, "Parent")
        child = build_collection(db_session, "Child", parent=parent, trashed=True)
        item = build_inbox_item(
            db_session,
            admin,
            state=InboxItemState.DISMISSED,
            target_collection_id=child.id,
        )
        child_id = child.id

        response = client.delete(
            f"/api/v1/admin/collections/{child_id}?hard=true", headers=_headers(admin)
        )

        assert response.status_code == 204, response.text
        db_session.expire_all()
        assert db_session.get(Collection, child_id) is None
        assert db_session.get(InboxItem, item.id).target_collection_id is None

    def test_hard_delete_refuses_a_collection_an_active_import_targets(
        self, client: TestClient, db_session: Session
    ) -> None:
        admin = build_user(db_session, "admin-815-active", superuser=True)
        target = build_collection(db_session, "Target", trashed=True)
        build_inbox_item(
            db_session,
            admin,
            state=InboxItemState.REVIEW,
            target_collection_id=target.id,
        )

        response = client.delete(
            f"/api/v1/admin/collections/{target.id}?hard=true",
            headers=_headers(admin),
        )

        assert response.status_code == 409, response.text
        assert response.json()["detail"] == "collection_has_active_imports"
        db_session.expire_all()
        assert db_session.get(Collection, target.id) is not None

    def test_hard_delete_file_also_removes_blob(
        self, client: TestClient, db_session: Session, tmp_path
    ) -> None:
        from app.modules.storage.storage_backend.runtime import get_backend

        admin = build_user(db_session, "admin-n", superuser=True)
        backend = get_backend()
        key = backend.blob_key("host", 1, "test-admin-hard-delete.bin")
        store_owned_bytes(
            db_session,
            backend,
            key,
            b"hello",
            object_kind="artifact",
        )
        assert backend.exists(key)

        model = build_model(db_session, name="host", slug="host", hash="9" * 64)

        file_row = build_file(
            db_session,
            model,
            path=key,
            filename="f.bin",
            file_type=FileType.STL,
            size_bytes=5,
            sha256="0" * 64,
        )

        file_id = file_row.id
        resp = client.delete(
            f"/api/v1/admin/files/{file_id}?hard=true", headers=_headers(admin)
        )
        assert resp.status_code == 204
        assert not backend.exists(key)
        db_session.expire_all()
        assert db_session.get(File, file_id) is None

    def test_hard_delete_external_file_preserves_nas_bytes(
        self, client: TestClient, db_session: Session, tmp_path
    ) -> None:
        admin = build_user(db_session, "admin-external-file", superuser=True)
        nas_path = tmp_path / "linked-model.stl"
        original = b"user-owned-nas-bytes"
        nas_path.write_bytes(original)

        model = build_model(db_session, name="linked", slug="linked", hash="8" * 64)
        file_row = build_file(
            db_session,
            model,
            path=str(nas_path),
            filename=nas_path.name,
            file_type=FileType.STL,
            size_bytes=len(original),
            sha256="1" * 64,
            external=True,
        )
        file_id = file_row.id

        response = client.delete(
            f"/api/v1/admin/files/{file_id}?hard=true",
            headers=_headers(admin),
        )

        assert response.status_code == 204
        db_session.expire_all()
        assert db_session.get(File, file_id) is None
        assert nas_path.read_bytes() == original

    def test_hard_deletes_a_document(
        self, client: TestClient, db_session: Session
    ) -> None:
        from app.db.models import Document, DocumentKind

        admin = build_user(db_session, "admin-doc-hard", superuser=True)
        document = Document(name="Manual", kind=DocumentKind.MARKDOWN, body="# Manual")
        db_session.add(document)
        db_session.commit()
        db_session.refresh(document)
        document_id = document.id

        response = client.delete(
            f"/api/v1/admin/documents/{document_id}?hard=true",
            headers=_headers(admin),
        )

        assert response.status_code == 204, response.text
        db_session.expire_all()
        assert db_session.get(Document, document_id) is None

    def test_hard_deletes_a_model(
        self, client: TestClient, db_session: Session
    ) -> None:
        admin = build_user(db_session, "admin-model-hard", superuser=True)
        model = build_model(
            db_session, name="Doomed", slug="doomed-admin", hash="c" * 64
        )
        model_id = model.id

        response = client.delete(
            f"/api/v1/admin/models/{model_id}?hard=true", headers=_headers(admin)
        )

        assert response.status_code == 204, response.text
        db_session.expire_all()
        assert db_session.get(Model, model_id) is None

    def test_hard_deletes_a_print_with_its_photos(
        self, client: TestClient, db_session: Session
    ) -> None:
        backend = get_backend()
        admin = build_user(db_session, "admin-print-hard", superuser=True)
        model = build_model(db_session, name="Printed", slug="printed-admin")
        artifact = build_file(db_session, model, external=True)
        doomed, kept = (build_print_job(db_session, artifact) for _ in range(2))
        photo = build_stored_print_photo(db_session, backend, doomed)
        other = build_stored_print_photo(db_session, backend, kept)
        photo_key = backend.print_photo_key(doomed.id, photo.filename)
        other_key = backend.print_photo_key(kept.id, other.filename)
        doomed_id, photo_id = doomed.id, photo.id

        response = client.delete(
            f"/api/v1/admin/print_jobs/{doomed_id}?hard=true", headers=_headers(admin)
        )

        assert response.status_code == 204, response.text
        db_session.expire_all()
        assert db_session.get(PrintJob, doomed_id) is None
        assert db_session.get(PrintPhoto, photo_id) is None
        assert not backend.exists(photo_key)
        assert backend.exists(other_key)

    def test_hard_deletes_a_row_with_no_storage_of_its_own(
        self, client: TestClient, db_session: Session
    ) -> None:
        from app.db.models import Printer

        admin = build_user(db_session, "admin-printer-hard", superuser=True)
        printer = build_printer(
            db_session, name="Retired", moonraker_url="http://retired.local:7125"
        )
        printer_id = printer.id

        response = client.delete(
            f"/api/v1/admin/printers/{printer_id}?hard=true", headers=_headers(admin)
        )

        # Most resources own no blobs; the generic branch just drops the row.
        assert response.status_code == 204, response.text
        db_session.expire_all()
        assert db_session.get(Printer, printer_id) is None

    def test_refuses_a_hard_delete_when_storage_ownership_is_unproven(
        self, client: TestClient, db_session: Session, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from app.modules.storage.storage_ownership import UnsafeStorageDeleteError

        admin = build_user(db_session, "admin-unproven", superuser=True)
        model = build_model(
            db_session, name="Unowned", slug="unowned-admin", hash="b" * 64
        )
        model_id = model.id

        def unproven(*_args: object, **_kwargs: object):
            raise UnsafeStorageDeleteError("storage_ownership_unverified")

        monkeypatch.setattr(admin_api, "hard_delete_model", unproven)

        response = client.delete(
            f"/api/v1/admin/models/{model_id}?hard=true", headers=_headers(admin)
        )

        # The bytes could be somebody's external library; refuse rather than guess.
        assert response.status_code == 409, response.text
        assert response.json()["detail"] == "storage_ownership_unverified"

    def test_keeps_the_row_when_a_hard_delete_is_refused(
        self, client: TestClient, db_session: Session, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from app.modules.storage.storage_ownership import UnsafeStorageDeleteError

        admin = build_user(db_session, "admin-unproven-kept", superuser=True)
        model = build_model(
            db_session, name="Unowned kept", slug="unowned-kept", hash="a" * 64
        )
        model_id = model.id

        def unproven(session, row, **_kwargs: object):
            session.delete(row)
            raise UnsafeStorageDeleteError("storage_ownership_unverified")

        monkeypatch.setattr(admin_api, "hard_delete_model", unproven)

        client.delete(
            f"/api/v1/admin/models/{model_id}?hard=true", headers=_headers(admin)
        )

        db_session.expire_all()
        assert db_session.get(Model, model_id) is not None


class TestRestoreResource:
    def test_restore_unknown_resource_404(
        self, client: TestClient, db_session: Session
    ) -> None:
        admin = build_user(db_session, "admin-o", superuser=True)
        resp = client.post("/api/v1/admin/bogus/1/restore", headers=_headers(admin))
        assert resp.status_code == 404
        assert resp.json()["detail"] == "resource_not_found"

    def test_restore_unknown_id_404(
        self, client: TestClient, db_session: Session
    ) -> None:
        admin = build_user(db_session, "admin-p", superuser=True)
        resp = client.post("/api/v1/admin/tags/999/restore", headers=_headers(admin))
        assert resp.status_code == 404
        assert resp.json()["detail"] == "resource_id_not_found"

    def test_restore_success(self, client: TestClient, db_session: Session) -> None:
        admin = build_user(db_session, "admin-q", superuser=True)
        tag = Tag(name="restorable", slug="restorable", deleted_at=utcnow())
        db_session.add(tag)
        db_session.commit()
        db_session.refresh(tag)

        resp = client.post(
            f"/api/v1/admin/tags/{tag.id}/restore", headers=_headers(admin)
        )
        assert resp.status_code == 200
        assert resp.json() == {"restored": True}
        db_session.refresh(tag)
        assert tag.deleted_at is None

    def test_restore_rejects_an_active_purge_claim(
        self, client: TestClient, db_session: Session
    ) -> None:
        admin = build_user(db_session, "admin-claimed-restore", superuser=True)
        model = build_model(
            db_session,
            name="Claimed restore",
            slug="claimed-restore",
            hash="9" * 64,
            deleted_at=utcnow(),
        )
        model.purge_token = "purge-in-progress"
        db_session.add(model)
        db_session.commit()

        response = client.post(
            f"/api/v1/admin/models/{model.id}/restore", headers=_headers(admin)
        )

        assert response.status_code == 409, response.text
        assert response.json()["detail"] == "storage_cleanup_blocked"

    def test_restore_refuses_a_collection_whose_name_a_live_sibling_holds(
        self, client: TestClient, db_session: Session
    ) -> None:
        admin = build_user(db_session, "admin-815-restore", superuser=True)
        trashed = build_collection(db_session, "Shelf", slug="shelf", trashed=True)
        build_collection(db_session, "SHELF", slug="shelf-2")

        response = client.post(
            f"/api/v1/admin/collections/{trashed.id}/restore", headers=_headers(admin)
        )

        assert response.status_code == 409, response.text
        assert response.json()["detail"] == "collection_already_exists"
        db_session.expire_all()
        assert db_session.get(Collection, trashed.id).deleted_at is not None


class TestAuditLog:
    def test_cookie_authenticated_mutation_records_actor(
        self, client: TestClient, db_session: Session
    ) -> None:
        install_audit_listeners()
        admin = build_user(db_session, "cookie-audit-admin", superuser=True)
        login = client.post(
            "/api/v1/auth/login",
            json={"username": admin.username, "password": "Password123"},
        )
        assert login.status_code == 200

        created = client.post(
            "/api/v1/admin/users",
            json={"username": "cookie-audit-target", "password": "Password123"},
        )

        assert created.status_code == 201
        audit_row = db_session.exec(
            select(AuditLog)
            .where(
                AuditLog.resource_type == "users",
                AuditLog.resource_id == created.json()["id"],
            )
            .order_by(AuditLog.id.desc())
        ).first()
        assert audit_row is not None
        assert audit_row.actor_id == admin.id

    def test_list_audit_returns_list(
        self, client: TestClient, db_session: Session
    ) -> None:
        # Other admin actions in this suite auto-log to audit_logs on their own
        # committed sessions (not rolled back with db_session), so this can't
        # assert an empty list — only that the endpoint returns valid shape.
        admin = build_user(db_session, "admin-r", superuser=True)
        resp = client.get("/api/v1/admin/audit", headers=_headers(admin))
        assert resp.status_code == 200
        assert isinstance(resp.json(), list)

    def test_list_audit_narrows_to_one_resource(
        self, client: TestClient, db_session: Session
    ) -> None:
        admin = build_user(db_session, "admin-s", superuser=True)
        db_session.add(
            AuditLog(
                actor_id=admin.id,
                action="update",
                resource_type="model",
                resource_id=1,
            )
        )
        db_session.add(
            AuditLog(
                actor_id=admin.id,
                action="update",
                resource_type="printer",
                resource_id=2,
            )
        )
        db_session.commit()

        resp = client.get(
            "/api/v1/admin/audit",
            params={"resource": "model", "resource_id": 1},
            headers=_headers(admin),
        )
        assert resp.status_code == 200
        rows = resp.json()
        assert len(rows) == 1
        assert rows[0]["resource_type"] == "model"

    def test_pages_through_tied_timestamps_without_repeating_a_row(
        self, client: TestClient, db_session: Session
    ) -> None:
        admin = build_user(db_session, "admin-tied-audit", superuser=True)
        tied = utcnow()
        rows = [
            AuditLog(
                actor_id=admin.id,
                action="update",
                resource_type="tied-audit-probe",
                resource_id=index,
                created_at=tied,
            )
            for index in range(5)
        ]
        db_session.add_all(rows)
        db_session.commit()

        seen: list[int] = []
        for offset in (0, 2, 4):
            page = client.get(
                "/api/v1/admin/audit",
                params={"resource": "tied-audit-probe", "limit": 2, "offset": offset},
                headers=_headers(admin),
            )
            assert page.status_code == 200
            seen.extend(row["id"] for row in page.json())

        assert seen == sorted((row.id for row in rows), reverse=True)


class TestRunGc:
    def test_run_gc(self, client: TestClient, db_session: Session) -> None:
        admin = build_user(db_session, "admin-t", superuser=True)
        resp = client.post("/api/v1/admin/gc", headers=_headers(admin))
        assert resp.status_code == 200
        assert isinstance(resp.json(), dict)

    def test_run_gc_is_a_preview_that_preserves_expired_data(
        self, client: TestClient, db_session: Session
    ) -> None:
        from datetime import timedelta

        admin = build_user(db_session, "admin-gc-preview", superuser=True)
        model = build_model(db_session, name="expired", slug="expired-gc-preview")
        model.deleted_at = utcnow() - timedelta(days=31)
        db_session.add(model)
        db_session.commit()

        resp = client.post("/api/v1/admin/gc", headers=_headers(admin))

        assert resp.status_code == 200
        assert resp.json()["state"] == "preview"
        assert resp.json()["rows"] == 0
        assert db_session.get(Model, model.id) is not None

    def test_active_plan_lists_items_by_ascending_id(
        self, client: TestClient, db_session: Session
    ) -> None:
        headers = _headers(build_user(db_session, "gc-order", superuser=True))
        build_library_at_scale(db_session, collections=1, models=198)
        expired = utcnow() - timedelta(days=365)
        build_model(db_session, "First", trashed=expired)
        build_model(db_session, "Second", trashed=expired)
        created = client.post("/api/v1/admin/gc", headers=headers)
        assert created.status_code == 200, created.text

        recovered = client.get("/api/v1/admin/gc", headers=headers)

        assert recovered.status_code == 200, recovered.text
        first, second = recovered.json()["items"]
        assert first["id"] < second["id"]

    def test_active_plan_can_be_recovered_after_a_page_reload(
        self, client: TestClient, db_session: Session
    ) -> None:
        admin = build_user(db_session, "admin-gc-recover", superuser=True)
        created = client.post("/api/v1/admin/gc", headers=_headers(admin))

        recovered = client.get("/api/v1/admin/gc", headers=_headers(admin))

        assert recovered.status_code == 200
        assert recovered.json()["id"] == created.json()["id"]
        assert recovered.json()["digest"] == created.json()["digest"]

    def test_gc_reads_distinguish_absence_from_unknown_id(
        self, client: TestClient, db_session: Session
    ) -> None:
        admin = build_user(db_session, "admin-gc-missing", superuser=True)

        active = client.get("/api/v1/admin/gc", headers=_headers(admin))
        missing = client.get("/api/v1/admin/gc/999999", headers=_headers(admin))

        assert active.status_code == 200
        assert active.json() is None
        assert missing.status_code == 404
        assert missing.json()["detail"] == "gc_plan_not_found"

    def test_second_preview_is_rejected_without_changing_the_first(
        self, client: TestClient, db_session: Session
    ) -> None:
        admin = build_user(db_session, "admin-gc-single", superuser=True)
        first = client.post("/api/v1/admin/gc", headers=_headers(admin))

        second = client.post("/api/v1/admin/gc", headers=_headers(admin))

        assert first.status_code == 200
        assert second.status_code == 409
        assert second.json()["detail"] == "gc_plan_active"

    @pytest.mark.parametrize("transition", ["approve", "abort", "finalize"])
    def test_gc_transitions_report_a_missing_durable_plan(
        self,
        client: TestClient,
        db_session: Session,
        transition: str,
    ) -> None:
        admin = build_user(db_session, f"admin-gc-missing-{transition}", superuser=True)
        kwargs = {"json": {"digest": "0" * 64}} if transition == "approve" else {}

        response = client.post(
            f"/api/v1/admin/gc/999999/{transition}",
            headers=_headers(admin),
            **kwargs,
        )

        assert response.status_code == 404
        assert response.json()["detail"] == "gc_plan_not_found"

    def test_gc_transition_routes_return_the_exact_durable_plan(
        self,
        client: TestClient,
        db_session: Session,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        admin = build_user(db_session, "admin-gc-transitions", superuser=True)
        created = client.post("/api/v1/admin/gc", headers=_headers(admin)).json()
        run = db_session.get(admin_api.GcRun, created["id"])
        assert run is not None
        persisted = client.get(f"/api/v1/admin/gc/{run.id}", headers=_headers(admin))
        assert persisted.status_code == 200, persisted.text
        assert persisted.json()["digest"] == created["digest"]
        approver = build_user(db_session, "gc-approver", superuser=True)

        def approve_plan(_session, run_id, digest, actor_id):
            assert actor_id == approver.id
            return run

        monkeypatch.setattr(admin_api.gc_planner, "approve_plan", approve_plan)
        monkeypatch.setattr(
            admin_api.gc_planner,
            "abort_plan",
            lambda _session, run_id: run,
        )
        monkeypatch.setattr(
            admin_api.gc_planner,
            "finalize_plan",
            lambda _session, run_id: run,
        )

        approved = client.post(
            f"/api/v1/admin/gc/{run.id}/approve",
            headers=_headers(approver),
            json={"digest": run.digest},
        )
        aborted = client.post(
            f"/api/v1/admin/gc/{run.id}/abort", headers=_headers(admin)
        )
        finalized = client.post(
            f"/api/v1/admin/gc/{run.id}/finalize", headers=_headers(admin)
        )

        assert approved.status_code == 200
        assert aborted.status_code == 200
        assert finalized.status_code == 200
        assert {
            approved.json()["id"],
            aborted.json()["id"],
            finalized.json()["id"],
        } == {run.id}


class TestReservationDeletion:
    @pytest.mark.parametrize(
        ("resource", "hard"),
        [
            ("print_jobs", True),
            ("print_jobs", False),
            ("printers", True),
            ("models", True),
            ("files", True),
        ],
    )
    def test_rejects_admin_deletion_with_open_stock(
        self, client, db_session, resource, hard
    ):
        from app.db.models import PrintJob, SpoolReservationAttempt, StockAttemptState

        admin = build_user(db_session, "admin-stock-purge", superuser=True)
        model = build_model(db_session, deleted_at=utcnow())
        artifact = build_file(db_session, model, filename="plate.gcode", external=True)
        printer = build_printer(db_session)
        job = build_print_job(
            db_session,
            artifact,
            printer=printer,
            state=PrintJobState.STARTED,
            spool_selection_target="stock-target",
        )
        db_session.add(
            SpoolReservationAttempt(
                job_id=job.id,
                printer_id=printer.id,
                plate_index=None,
                selection_target="stock-target",
                state=StockAttemptState.COMMAND_PENDING,
                demands_g={"12": "60"},
            )
        )
        db_session.commit()
        row = {
            "print_jobs": job,
            "printers": printer,
            "models": model,
            "files": artifact,
        }[resource]
        job_id = job.id
        printer_id = printer.id

        response = client.delete(
            f"/api/v1/admin/{resource}/{row.id}",
            params={"hard": hard},
            headers=_headers(admin),
        )

        assert response.status_code == 409, response.text
        assert response.json()["detail"] == "stock_accounting_pending"
        db_session.expire_all()
        saved_job = db_session.get_one(PrintJob, job_id)
        assert saved_job.deleted_at is None
        assert saved_job.printer_id == printer_id

    @pytest.mark.parametrize("hard", [False, True], ids=["hidden", "purged"])
    def test_a_removed_job_frees_its_printer(self, client, db_session, hard):
        from app.db.models import PrinterDispatchLease

        admin = build_user(db_session, "admin-job-removal", superuser=True)
        printer = build_printer(db_session)
        job = build_print_job(
            db_session,
            a_gcode_artifact(db_session, "Removed plate"),
            printer=printer,
            state=PrintJobState.PRINTING,
        )
        db_session.add(PrinterDispatchLease(printer_id=printer.id, job_id=job.id))
        db_session.commit()
        printer_id = printer.id

        response = client.delete(
            f"/api/v1/admin/print_jobs/{job.id}",
            params={"hard": hard},
            headers=_headers(admin),
        )

        assert response.status_code == 204, response.text
        db_session.expire_all()
        assert db_session.get(PrinterDispatchLease, printer_id) is None

    @pytest.mark.parametrize("hard", [False, True], ids=["hidden", "purged"])
    def test_a_job_being_uploaded_stays(self, client, db_session, hard):
        from app.db.models import PrinterDispatchLease, PrintJob

        admin = build_user(db_session, "admin-upload-removal", superuser=True)
        printer = build_printer(db_session)
        job = build_print_job(
            db_session,
            a_gcode_artifact(db_session, "Uploading plate"),
            printer=printer,
            state=PrintJobState.UPLOADING,
        )
        db_session.add(PrinterDispatchLease(printer_id=printer.id, job_id=job.id))
        db_session.commit()
        job_id, printer_id = job.id, printer.id

        response = client.delete(
            f"/api/v1/admin/print_jobs/{job_id}",
            params={"hard": hard},
            headers=_headers(admin),
        )

        assert response.status_code == 409, response.text
        assert response.json()["detail"] == "storage_cleanup_blocked"
        db_session.expire_all()
        assert db_session.get_one(PrintJob, job_id).deleted_at is None
        assert db_session.get(PrinterDispatchLease, printer_id) is not None

    @pytest.mark.parametrize("expired_batch", [False, True])
    def test_reports_stock_conflict_on_model_purge(
        self, client, db_session, expired_batch
    ):
        from app.db.models import SpoolReservationAttempt, StockAttemptState

        admin = build_user(db_session, "model-stock-purge", superuser=True)
        model = build_model(db_session, deleted_at=utcnow() - timedelta(days=365))
        artifact = build_file(db_session, model, filename="plate.gcode", external=True)
        job = build_print_job(
            db_session,
            artifact,
            state=PrintJobState.STARTED,
            spool_selection_target="stock-target",
        )
        db_session.add(
            SpoolReservationAttempt(
                job_id=job.id,
                printer_id=None,
                plate_index=None,
                selection_target="stock-target",
                state=StockAttemptState.COMMAND_PENDING,
                demands_g={"12": "60"},
            )
        )
        db_session.commit()

        path = (
            "/api/v1/models/trash/expired"
            if expired_batch
            else f"/api/v1/models/{model.id}/purge"
        )
        response = client.delete(path, headers=_headers(admin))

        assert response.status_code == 409, response.text
        assert response.json()["detail"] == "stock_accounting_pending"

    def test_reconciles_terminal_receipt_after_model_purge(self, client, db_session):
        from app.db.models import SpoolReservationAttempt, StockAttemptState
        from app.db.models.spool_consumption import SpoolConsumptionReceipt
        from tests.factories.ops import build_spool_consumption_receipt

        admin = build_user(db_session, "model-stock-receipt", superuser=True)
        model = build_model(db_session, deleted_at=utcnow())
        artifact = build_file(db_session, model, filename="plate.gcode", external=True)
        printer = build_printer(db_session)
        job = build_print_job(
            db_session,
            artifact,
            printer=printer,
            state=PrintJobState.COMPLETED,
            spool_selection_target="stock-target",
        )
        receipt = build_spool_consumption_receipt(
            db_session,
            printer.id,
            finished_at=utcnow(),
            print_job_id=job.id,
            print_job_ref=job.id,
            spool_selection_target="stock-target",
            spool_id=12,
        )
        receipt_id = receipt.id
        attempt = SpoolReservationAttempt(
            job_id=job.id,
            printer_id=printer.id,
            plate_index=None,
            selection_target="stock-target",
            state=StockAttemptState.TERMINAL,
            demands_g={"12": "60"},
            receipt_id=receipt_id,
        )
        db_session.add(attempt)
        db_session.commit()
        attempt_id = attempt.id
        headers = _headers(admin)

        purge = client.delete(f"/api/v1/models/{model.id}/purge", headers=headers)
        assert purge.status_code == 200, purge.text
        path = f"/api/v1/spoolman/consumption-receipts/{receipt_id}"
        detail = client.get(path, headers=headers)
        assert detail.status_code == 200, detail.text
        reconciled = client.post(
            f"{path}/reconcile",
            headers={**headers, "If-Match": detail.headers["ETag"]},
            json={"resolution": "no_adjustment_needed"},
        )

        assert reconciled.status_code == 200, reconciled.text
        assert reconciled.json()["state"] == "reconciled"
        db_session.expire_all()
        saved = db_session.get_one(SpoolReservationAttempt, attempt_id)
        assert saved.job_id is None
        assert saved.receipt_id == receipt_id
        assert (
            db_session.get_one(SpoolConsumptionReceipt, receipt_id).print_job_ref
            is None
        )
