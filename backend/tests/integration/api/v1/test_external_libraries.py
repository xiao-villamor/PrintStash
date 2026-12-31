"""Mirroring a folder on a NAS into the library, without ever owning its bytes.

An external library is somebody else's directory. PrintStash indexes what is in it and
shows it beside the vault, but the files stay where they are and stay theirs — so the
whole surface is built around not touching them. Deleting the library trashes the index
and leaves the folder alone; a scan that finds an empty or unmounted root aborts rather
than concluding everything was deleted.

The path validation is the security half. A root that overlaps the vault, the staging
directory, the backup directory, the SQLite database file, the secrets key, or **another
external library** is refused, because a scan that walked into any of those would index
PrintStash's own storage as if a user had put it there — and a write-back would then
overwrite it. A scan path is confined to the root for the same reason.
"""

from __future__ import annotations

import errno
import json
import os
from datetime import timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session, select

from app.api.v1.external_libraries import _to_read
from app.core.config import _overlay
from app.core.time import utcnow
from app.db.models import (
    Collection,
    ExternalLibrary,
    ExternalLibraryCheckpoint,
    File,
    JobKind,
    JobState,
    LibrarySourceKind,
    Model,
    StorageConnectionPurpose,
)
from app.db.scopes import live
from app.modules.administration import runtime_config
from app.modules.sources import external_library
from app.modules.storage import root_markers
from app.modules.work.jobs import jobs
from tests._env import use_local_storage
from tests.factories import (
    build_collection,
    build_external_library,
    build_file,
    build_model,
    build_storage_connection,
)
from tests.integration.modules.sources.external_library._helpers import (
    CUBE_STL,
    make_read_only,
    make_writable,
    tree_snapshot,
)
from tests.paths import FIXTURES_DIR

FIXTURE_GCODE = FIXTURES_DIR / "sample.gcode"


def _enable_feature(session: Session) -> None:
    runtime_config.set_external_libraries_enabled(session, True)


def _drop_gcode(dest_dir: Path, name: str, marker: str | None = None) -> Path:
    """Put a real slicer G-code file into the NAS folder, the way a user would.

    A `marker` appends a unique trailer so the file hashes distinctly, which is what
    makes it a distinct deduplicated Model rather than a second path to the same one.
    """
    dest_dir.mkdir(parents=True, exist_ok=True)
    target = dest_dir / name
    base = FIXTURE_GCODE.read_bytes()
    target.write_bytes(
        base + f"\n; unique-marker {marker}\nG1 X0 Y0\n".encode() if marker else base
    )
    return target


def _external_files(session: Session, *, live_only: bool = True) -> list[File]:
    """Every indexed file that lives outside the vault."""
    stmt = select(File).where(File.is_external == True)  # noqa: E712
    if live_only:
        stmt = stmt.where(live(File))
    session.expire_all()
    return list(session.exec(stmt).all())


class TestFeatureGate:
    def test_api_gated_when_feature_disabled(
        self, tmp_path: Path, client, db_session: Session, auth_headers: dict
    ) -> None:
        nas = tmp_path / "nas"
        nas.mkdir(parents=True)
        # Feature OFF by default → endpoints respond feature_disabled.
        resp = client.get("/api/v1/libraries", headers=auth_headers)
        assert resp.status_code == 404
        assert resp.json()["detail"] == "feature_disabled"

        create = client.post(
            "/api/v1/libraries",
            headers=auth_headers,
            json={"name": "nas", "root_path": str(nas)},
        )
        assert create.status_code == 404


class TestCreateLibrary:
    def test_the_library_endpoints_accept_only_a_valid_root_path(
        self, tmp_path: Path, client, db_session: Session, auth_headers: dict
    ) -> None:
        _enable_feature(db_session)
        nas = tmp_path / "nas"
        nas.mkdir(parents=True)

        # Non-existent path is rejected.
        bad = client.post(
            "/api/v1/libraries",
            headers=auth_headers,
            json={"name": "x", "root_path": str(tmp_path / "missing")},
        )
        assert bad.status_code == 400
        assert bad.json()["detail"] == "root_path_not_a_directory"

        # Invalid cron is rejected.
        bad_cron = client.post(
            "/api/v1/libraries",
            headers=auth_headers,
            json={"name": "x", "root_path": str(nas), "scan_schedule": "not a cron"},
        )
        assert bad_cron.status_code == 400
        assert bad_cron.json()["detail"] == "invalid_cron_schedule"

        created = client.post(
            "/api/v1/libraries",
            headers=auth_headers,
            json={
                "name": "nas",
                "root_path": str(nas),
                "scan_schedule": "0 */6 * * *",
                "watch_mode": "off",
            },
        )
        assert created.status_code == 201, created.text
        lib_id = created.json()["id"]
        assert created.json()["collection_mode"] == "mirror"
        assert created.json()["scan_schedule"] == "0 */6 * * *"
        assert created.json()["watch_mode"] == "off"
        assert created.json()["binding_state"] == "bound"
        assert created.json()["binding_reason"] is None
        # Read-only by default: write-back can be switched on for this folder.
        assert created.json()["root_enrollable"] is True
        # fs_kind is detected on create; watching is off so it's inactive.
        assert created.json()["fs_kind"] in {"local", "network", "unknown"}
        assert created.json()["watch_active"] is False

        listed = client.get("/api/v1/libraries", headers=auth_headers)
        assert listed.status_code == 200
        assert len(listed.json()) == 1

        patched = client.patch(
            f"/api/v1/libraries/{lib_id}",
            headers=auth_headers,
            json={"enabled": False},
        )
        assert patched.status_code == 200
        assert patched.json()["enabled"] is False

        deleted = client.delete(f"/api/v1/libraries/{lib_id}", headers=auth_headers)
        assert deleted.status_code == 200
        assert deleted.json()["deleted"] is True
        assert client.get("/api/v1/libraries", headers=auth_headers).json() == []

    @pytest.mark.parametrize("role", ["data_dir", "rustic_root"])
    def test_external_library_cannot_overlap_private_storage(
        self, tmp_path: Path, client, db_session: Session, auth_headers: dict, role: str
    ) -> None:
        use_local_storage(tmp_path)
        _enable_feature(db_session)
        _overlay["rustic_root"] = tmp_path / "repositories"
        nested = Path(_overlay[role]) / "nextcloud"
        nested.mkdir(parents=True)

        response = client.post(
            "/api/v1/libraries",
            headers=auth_headers,
            json={"name": "unsafe", "root_path": str(nested)},
        )

        assert response.status_code == 400
        assert response.json()["detail"] == "root_path_overlaps_managed_storage"
        assert db_session.exec(select(ExternalLibrary)).all() == []

    def test_a_foreign_marker_does_not_block_a_read_only_source(
        self, tmp_path: Path, client, db_session: Session, auth_headers: dict
    ) -> None:
        """Another installation's write-back marker is just a file to a reader."""
        _enable_feature(db_session)
        root = tmp_path / "nas"
        root.mkdir()
        (root / root_markers.ROOT_MARKER_FILENAME).write_text(
            json.dumps(
                {
                    "format": 1,
                    "installation": "f" * 64,
                    "role": "external-library",
                    "library_id": 999,
                    "root_identity": "e" * 64,
                }
            ),
            encoding="utf-8",
        )

        response = client.post(
            "/api/v1/libraries",
            headers=auth_headers,
            json={"name": "shared", "root_path": str(root)},
        )

        assert response.status_code == 201, response.text

    def test_read_only_root_is_added_without_writing_to_it(
        self,
        tmp_path: Path,
        client: TestClient,
        db_session: Session,
        auth_headers: dict,
    ) -> None:
        _enable_feature(db_session)
        root = tmp_path / "read-only-nas"
        _drop_gcode(root, "benchy.gcode")
        make_read_only(root)
        before = tree_snapshot(root)
        try:
            response = client.post(
                "/api/v1/libraries",
                headers=auth_headers,
                json={"name": "read-only", "root_path": str(root)},
            )
            after = tree_snapshot(root)
        finally:
            make_writable(root)

        assert response.status_code == 201, response.text
        assert after == before

    def test_a_new_mounted_source_is_read_only(
        self,
        tmp_path: Path,
        client: TestClient,
        db_session: Session,
        auth_headers: dict,
    ) -> None:
        _enable_feature(db_session)
        root = tmp_path / "nas"
        root.mkdir()

        response = client.post(
            "/api/v1/libraries",
            headers=auth_headers,
            json={"name": "nas", "root_path": str(root)},
        )

        body = response.json()
        assert (body["writeback_enabled"], body["binding_state"]) == (False, "bound")

    def test_create_library_rejects_unreadable_root(
        self,
        tmp_path: Path,
        client,
        db_session: Session,
        auth_headers: dict,
        monkeypatch,
    ) -> None:
        _enable_feature(db_session)
        nas = tmp_path / "nas"
        nas.mkdir(parents=True)

        import app.api.v1.external_libraries as ext_api

        monkeypatch.setattr(ext_api.os, "access", lambda *_a, **_k: False)
        resp = client.post(
            "/api/v1/libraries",
            headers=auth_headers,
            json={"name": "x", "root_path": str(nas)},
        )
        assert resp.status_code == 400
        assert resp.json()["detail"] == "root_path_unreadable"

    def test_create_library_schedules_watcher_refresh(
        self, tmp_path: Path, client, db_session: Session, auth_headers: dict
    ) -> None:
        _enable_feature(db_session)
        nas = tmp_path / "nas"
        nas.mkdir(parents=True)

        class _FakeWatcher:
            refreshed = False

            def request_refresh(self) -> None:
                _FakeWatcher.refreshed = True

        client.app.state.library_watcher = _FakeWatcher()
        try:
            resp = client.post(
                "/api/v1/libraries",
                headers=auth_headers,
                json={"name": "watched", "root_path": str(nas)},
            )
            assert resp.status_code == 201
            assert _FakeWatcher.refreshed is True
        finally:
            client.app.state.library_watcher = None


class TestUpdateLibrary:
    def test_updating_the_root_path_recomputes_the_filesystem_kind(
        self, tmp_path: Path, client, db_session: Session, auth_headers: dict
    ) -> None:
        _enable_feature(db_session)
        first_root = tmp_path / "first"
        first_root.mkdir()
        second_root = tmp_path / "second"
        second_root.mkdir()
        lib = build_external_library(
            db_session, first_root, name="nas", writeback_enabled=True
        )
        # A real collection. `target_collection_id` is a foreign key, so an id that
        # merely happens to be free is refused here exactly as it is on a fresh
        # install. The endpoint does not validate it itself, which is why the
        # literal 42 this used to pass was a 500 on one supported schema and a
        # dangling reference on the other.
        target = build_collection(db_session, name="Target")

        resp = client.patch(
            f"/api/v1/libraries/{lib.id}",
            headers=auth_headers,
            json={
                "root_path": str(second_root),
                "name": "renamed",
                "scan_schedule": "0 0 * * *",
                "watch_mode": "events",
                "collection_mode": "single",
                "target_collection_id": target.id,
            },
        )
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["root_path"] == str(second_root)
        assert body["name"] == "renamed"
        assert body["scan_schedule"] == "0 0 * * *"
        assert body["watch_mode"] == "events"
        assert body["collection_mode"] == "single"
        assert body["target_collection_id"] == target.id
        # The new folder is not enrolled: write-back is off until switched on.
        assert (body["writeback_enabled"], body["binding_state"]) == (False, "bound")
        assert body["root_enrollable"] is True


class TestRemoteSourceFolder:
    def _remote(self, session: Session, **overrides) -> ExternalLibrary:
        connection = build_storage_connection(
            session, purpose=StorageConnectionPurpose.LIBRARY
        )
        return build_external_library(
            session,
            f"source://{connection.id}/",
            source_kind=LibrarySourceKind.S3,
            connection_id=connection.id,
            source_prefix="",
            watch_mode="off",
            **overrides,
        )

    def test_a_source_that_indexed_nothing_can_move_to_another_folder(
        self, client, db_session: Session, auth_headers: dict
    ) -> None:
        _enable_feature(db_session)
        lib = self._remote(db_session)

        resp = client.patch(
            f"/api/v1/libraries/{lib.id}",
            headers=auth_headers,
            json={"source_prefix": "/thingi10k/"},
        )

        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["source_prefix"] == "thingi10k"
        assert body["root_path"] == f"source://{lib.connection_id}/thingi10k"
        assert body["last_scan_summary"] is None

    def test_a_stale_scan_cursor_does_not_follow_the_source_to_its_new_folder(
        self, client, db_session: Session, auth_headers: dict
    ) -> None:
        _enable_feature(db_session)
        lib = self._remote(db_session)
        db_session.add(
            ExternalLibraryCheckpoint(
                library_id=lib.id, epoch="old", cursor="old-cursor"
            )
        )
        db_session.commit()

        client.patch(
            f"/api/v1/libraries/{lib.id}",
            headers=auth_headers,
            json={"source_prefix": "other"},
        )

        db_session.expire_all()
        assert (
            db_session.exec(
                select(ExternalLibraryCheckpoint).where(
                    ExternalLibraryCheckpoint.library_id == lib.id
                )
            ).first()
            is None
        )

    def test_a_source_with_indexed_files_cannot_move(
        self, client, db_session: Session, auth_headers: dict
    ) -> None:
        _enable_feature(db_session)
        lib = self._remote(db_session)
        model = build_model(db_session, "indexed")
        build_file(
            db_session,
            model,
            filename="a.stl",
            external=True,
            external_library_id=lib.id,
            source_key="a.stl",
        )

        resp = client.patch(
            f"/api/v1/libraries/{lib.id}",
            headers=auth_headers,
            json={"source_prefix": "elsewhere"},
        )

        assert resp.status_code == 409
        assert resp.json()["detail"] == "library_source_prefix_has_files"
        db_session.refresh(lib)
        assert lib.source_prefix == ""

    def test_the_same_folder_is_not_a_change(
        self, client, db_session: Session, auth_headers: dict
    ) -> None:
        _enable_feature(db_session)
        lib = self._remote(db_session)
        build_file(
            db_session,
            build_model(db_session, "indexed"),
            filename="a.stl",
            external=True,
            external_library_id=lib.id,
            source_key="a.stl",
        )

        resp = client.patch(
            f"/api/v1/libraries/{lib.id}",
            headers=auth_headers,
            json={"source_prefix": "/"},
        )

        assert resp.status_code == 200, resp.text

    @pytest.mark.parametrize("prefix", ["../up", "a/../b", "a//b"])
    def test_a_traversing_folder_is_refused(
        self, client, db_session: Session, auth_headers: dict, prefix: str
    ) -> None:
        _enable_feature(db_session)
        lib = self._remote(db_session)

        resp = client.patch(
            f"/api/v1/libraries/{lib.id}",
            headers=auth_headers,
            json={"source_prefix": prefix},
        )

        assert resp.status_code == 400
        assert resp.json()["detail"] == "library_source_prefix_invalid"

    def test_a_mounted_source_has_no_remote_folder(
        self, tmp_path: Path, client, db_session: Session, auth_headers: dict
    ) -> None:
        _enable_feature(db_session)
        lib = build_external_library(db_session, tmp_path, name="nas")

        resp = client.patch(
            f"/api/v1/libraries/{lib.id}",
            headers=auth_headers,
            json={"source_prefix": "x"},
        )

        assert resp.status_code == 400
        assert resp.json()["detail"] == "library_source_prefix_remote_only"


class TestRootEnrollment:
    def test_orphan_marker_remains_explicitly_enrollable(
        self, tmp_path: Path, client, db_session: Session, auth_headers: dict
    ) -> None:
        _enable_feature(db_session)
        root = tmp_path / "nas"
        root.mkdir()
        lib = build_external_library(
            db_session, root, root_identity=None, name="nas", writeback_enabled=True
        )
        (root / root_markers.ROOT_MARKER_FILENAME).write_text(
            json.dumps(
                {
                    "format": 1,
                    "installation": "a" * 64,
                    "role": "external-library",
                    "library_id": lib.id,
                    "root_identity": "b" * 64,
                }
            ),
            encoding="utf-8",
        )

        response = client.get("/api/v1/libraries", headers=auth_headers)

        assert response.status_code == 200
        assert response.json()[0]["binding_state"] == "unbound"
        assert response.json()[0]["root_enrollable"] is True

    def test_legacy_root_can_be_enrolled_with_exact_path_confirmation(
        self, tmp_path: Path, client, db_session: Session, auth_headers: dict
    ) -> None:
        _enable_feature(db_session)
        root = tmp_path / "nas"
        root.mkdir()
        lib = build_external_library(db_session, root, root_identity=None, name="nas")

        response = client.post(
            f"/api/v1/libraries/{lib.id}/root/enroll",
            headers=auth_headers,
            json={"confirm_root_path": str(root)},
        )

        assert response.status_code == 200, response.text
        assert response.json()["writeback_enabled"] is True
        assert response.json()["binding_state"] == "bound"
        assert response.json()["root_enrollable"] is False
        assert (root / root_markers.ROOT_MARKER_FILENAME).exists()

    def test_enrollment_rejects_a_different_confirmed_path(
        self, tmp_path: Path, client, db_session: Session, auth_headers: dict
    ) -> None:
        _enable_feature(db_session)
        root = tmp_path / "nas"
        other = tmp_path / "other"
        root.mkdir()
        other.mkdir()
        lib = build_external_library(db_session, root, root_identity=None, name="nas")

        response = client.post(
            f"/api/v1/libraries/{lib.id}/root/enroll",
            headers=auth_headers,
            json={"confirm_root_path": str(other)},
        )

        assert response.status_code == 400
        assert response.json()["detail"] == "root_path_confirmation_mismatch"

    def test_update_library_rejects_invalid_schedule(
        self, tmp_path: Path, client, db_session: Session, auth_headers: dict
    ) -> None:
        _enable_feature(db_session)
        nas = tmp_path / "nas"
        nas.mkdir()
        lib = build_external_library(db_session, nas, name="nas")

        resp = client.patch(
            f"/api/v1/libraries/{lib.id}",
            headers=auth_headers,
            json={"scan_schedule": "not a cron"},
        )
        assert resp.status_code == 400
        assert resp.json()["detail"] == "invalid_cron_schedule"

    def test_update_library_unknown_id_404(
        self, client, db_session: Session, auth_headers: dict
    ) -> None:
        _enable_feature(db_session)
        resp = client.patch(
            "/api/v1/libraries/999999",
            headers=auth_headers,
            json={"enabled": False},
        )
        assert resp.status_code == 404
        assert resp.json()["detail"] == "library_not_found"


class TestWriteback:
    def _patch(self, client, headers: dict, lib_id: int, enabled: bool):
        return client.patch(
            f"/api/v1/libraries/{lib_id}",
            headers=headers,
            json={"writeback_enabled": enabled},
        )

    def test_enabling_writeback_creates_the_marker(
        self, tmp_path: Path, client, db_session: Session, auth_headers: dict
    ) -> None:
        _enable_feature(db_session)
        root = tmp_path / "nas"
        root.mkdir()
        lib = build_external_library(db_session, root, name="nas")

        response = self._patch(client, auth_headers, lib.id, True)

        assert response.status_code == 200, response.text
        assert response.json()["writeback_enabled"] is True
        assert (root / root_markers.ROOT_MARKER_FILENAME).is_file()

    def test_enabling_writeback_needs_a_writable_root(
        self,
        tmp_path: Path,
        client,
        db_session: Session,
        auth_headers: dict,
        monkeypatch,
    ) -> None:
        _enable_feature(db_session)
        root = tmp_path / "nas"
        root.mkdir()
        lib = build_external_library(db_session, root, name="nas")
        import app.modules.sources.root_binding as root_binding

        monkeypatch.setattr(
            root_binding.os, "access", lambda _root, mode: not mode & os.W_OK
        )

        response = self._patch(client, auth_headers, lib.id, True)

        assert response.status_code == 409
        assert response.json()["detail"] == "root_marker_unwritable"

    def test_a_refused_writeback_leaves_the_source_read_only(
        self,
        tmp_path: Path,
        client,
        db_session: Session,
        auth_headers: dict,
        monkeypatch,
    ) -> None:
        _enable_feature(db_session)
        root = tmp_path / "nas"
        root.mkdir()
        lib = build_external_library(db_session, root, name="nas")

        def reject_marker(*_args: object, **_kwargs: object) -> bool:
            raise OSError(errno.EROFS, "read-only file system")

        monkeypatch.setattr(
            "app.modules.sources.root_binding._create_marker", reject_marker
        )

        self._patch(client, auth_headers, lib.id, True)

        db_session.expire_all()
        stored = db_session.get(ExternalLibrary, lib.id)
        assert stored is not None
        assert (stored.writeback_enabled, stored.root_identity) == (False, None)

    def test_enabling_writeback_refuses_a_conflicting_marker(
        self, tmp_path: Path, client, db_session: Session, auth_headers: dict
    ) -> None:
        _enable_feature(db_session)
        root = tmp_path / "nas"
        root.mkdir()
        lib = build_external_library(db_session, root, name="nas")
        foreign = {
            "format": 1,
            "installation": "f" * 64,
            "role": "external-library",
            "library_id": 999,
            "root_identity": "e" * 64,
        }
        marker = root / root_markers.ROOT_MARKER_FILENAME
        marker.write_text(json.dumps(foreign), encoding="utf-8")

        response = self._patch(client, auth_headers, lib.id, True)

        assert response.status_code == 409
        assert response.json()["detail"] == "root_marker_conflict"
        assert json.loads(marker.read_text(encoding="utf-8")) == foreign

    def test_disabling_writeback_keeps_the_marker(
        self, tmp_path: Path, client, db_session: Session, auth_headers: dict
    ) -> None:
        _enable_feature(db_session)
        root = tmp_path / "nas"
        root.mkdir()
        lib = build_external_library(db_session, root, writeback_enabled=True)
        marker = root / root_markers.ROOT_MARKER_FILENAME
        payload = marker.read_bytes()

        response = self._patch(client, auth_headers, lib.id, False)

        assert response.status_code == 200, response.text
        assert response.json()["writeback_enabled"] is False
        assert marker.read_bytes() == payload

    def test_a_remote_source_cannot_enable_writeback(
        self, client, db_session: Session, auth_headers: dict
    ) -> None:
        _enable_feature(db_session)
        connection = build_storage_connection(
            db_session, purpose=StorageConnectionPurpose.LIBRARY
        )
        lib = build_external_library(
            db_session,
            f"source://{connection.id}/models",
            source_kind=LibrarySourceKind.S3,
            connection_id=connection.id,
            source_prefix="models",
        )

        response = self._patch(client, auth_headers, lib.id, True)

        assert response.status_code == 409
        assert response.json()["detail"] == "remote_writeback_disabled"


class TestRemovalApproval:
    def test_an_anonymous_caller_is_refused(
        self, tmp_path: Path, client, db_session: Session
    ) -> None:
        _enable_feature(db_session)
        root = tmp_path / "nas"
        root.mkdir()
        lib = build_external_library(db_session, root, pending_removal_count=40)

        response = client.post(
            f"/api/v1/libraries/{lib.id}/removals/approve", json={"expected": 40}
        )

        assert response.status_code == 401
        db_session.expire_all()
        assert db_session.get(ExternalLibrary, lib.id).approved_removal_count is None

    def test_a_member_cannot_approve_removals(
        self, tmp_path: Path, client, db_session: Session, user_headers
    ) -> None:
        _enable_feature(db_session)
        root = tmp_path / "nas"
        root.mkdir()
        lib = build_external_library(db_session, root, pending_removal_count=40)

        response = client.post(
            f"/api/v1/libraries/{lib.id}/removals/approve",
            headers=user_headers(),
            json={"expected": 40},
        )

        assert response.status_code == 403
        db_session.expire_all()
        assert db_session.get(ExternalLibrary, lib.id).approved_removal_count is None

    def test_an_unknown_library_is_not_found(
        self, client, db_session: Session, auth_headers: dict
    ) -> None:
        _enable_feature(db_session)

        response = client.post(
            "/api/v1/libraries/987654/removals/approve",
            headers=auth_headers,
            json={"expected": 1},
        )

        assert response.status_code == 404
        assert response.json()["detail"] == "library_not_found"

    def test_approving_a_stale_count_is_refused(
        self, tmp_path: Path, client, db_session: Session, auth_headers: dict
    ) -> None:
        _enable_feature(db_session)
        root = tmp_path / "nas"
        root.mkdir()
        lib = build_external_library(db_session, root, pending_removal_count=40)

        response = client.post(
            f"/api/v1/libraries/{lib.id}/removals/approve",
            headers=auth_headers,
            json={"expected": 39},
        )

        assert response.status_code == 409
        assert response.json()["detail"] == "removal_approval_stale"

    def test_nothing_pending_cannot_be_approved(
        self, tmp_path: Path, client, db_session: Session, auth_headers: dict
    ) -> None:
        _enable_feature(db_session)
        root = tmp_path / "nas"
        root.mkdir()
        lib = build_external_library(db_session, root)

        response = client.post(
            f"/api/v1/libraries/{lib.id}/removals/approve",
            headers=auth_headers,
            json={"expected": 3},
        )

        assert response.status_code == 409

    def test_approval_records_the_count_for_the_next_scan(
        self, tmp_path: Path, client, db_session: Session, auth_headers: dict
    ) -> None:
        _enable_feature(db_session)
        root = tmp_path / "nas"
        root.mkdir()
        lib = build_external_library(db_session, root, pending_removal_count=40)

        response = client.post(
            f"/api/v1/libraries/{lib.id}/removals/approve",
            headers=auth_headers,
            json={"expected": 40},
        )

        assert response.status_code == 202, response.text
        listed = client.get("/api/v1/libraries", headers=auth_headers).json()
        assert listed[0]["approved_removal_count"] == 40

    def test_approval_queues_a_full_scan(
        self, tmp_path: Path, client, db_session: Session, auth_headers: dict
    ) -> None:
        _enable_feature(db_session)
        root = tmp_path / "nas"
        root.mkdir()
        lib = build_external_library(db_session, root, pending_removal_count=40)

        response = client.post(
            f"/api/v1/libraries/{lib.id}/removals/approve",
            headers=auth_headers,
            json={"expected": 40},
        )

        job = jobs.get(response.json()["job_id"])
        db_session.expire_all()
        stored = db_session.get(ExternalLibrary, lib.id)
        assert job is not None
        assert stored is not None
        assert (job.kind, stored.scan_requested_path) == (JobKind.SOURCES_SCAN, None)
        assert stored.scan_requested_at is not None


class TestTargetCollection:
    """`target_collection_id` names a real collection, on both write paths.

    It is a foreign key, so an unknown id was a 500 on a fresh installation and a
    dangling reference on one upgraded from an older release — the two supported
    schemas disagree about it (see
    `tests/integration/db/migrations/test_models_versus_chain.py`). Neither is an
    answer to a bad request.
    """

    def test_create_refuses_a_collection_that_does_not_exist(
        self, tmp_path: Path, client, db_session: Session, auth_headers: dict
    ) -> None:
        _enable_feature(db_session)
        root = tmp_path / "nas"
        root.mkdir()

        resp = client.post(
            "/api/v1/libraries",
            headers=auth_headers,
            json={
                "name": "nas",
                "root_path": str(root),
                "collection_mode": "single",
                "target_collection_id": 4242,
            },
        )

        assert resp.status_code == 404, resp.text
        assert resp.json()["detail"] == "collection_not_found"

    def test_update_refuses_a_collection_that_does_not_exist(
        self, tmp_path: Path, client, db_session: Session, auth_headers: dict
    ) -> None:
        _enable_feature(db_session)
        root = tmp_path / "nas"
        root.mkdir()
        lib = build_external_library(db_session, root, name="nas")

        resp = client.patch(
            f"/api/v1/libraries/{lib.id}",
            headers=auth_headers,
            json={"target_collection_id": 4242},
        )

        assert resp.status_code == 404, resp.text
        assert resp.json()["detail"] == "collection_not_found"


class TestDeleteLibrary:
    def test_delete_library_unknown_id_404(
        self, client, db_session: Session, auth_headers: dict
    ) -> None:
        _enable_feature(db_session)
        resp = client.delete("/api/v1/libraries/999999", headers=auth_headers)
        assert resp.status_code == 404
        assert resp.json()["detail"] == "library_not_found"

    def test_delete_library_via_api_trashes_index_but_keeps_nas_bytes(
        self, tmp_path: Path, client, db_session: Session, auth_headers: dict
    ) -> None:
        use_local_storage(tmp_path)
        _enable_feature(db_session)
        nas = tmp_path / "nas"
        p1 = _drop_gcode(nas, "a.gcode", marker="a")
        p2 = _drop_gcode(nas, "b.gcode", marker="b")
        lib = build_external_library(db_session, nas, name="nas")
        lib_id = lib.id
        external_library.scan_library(lib_id)
        assert len(_external_files(db_session)) == 2

        resp = client.delete(f"/api/v1/libraries/{lib_id}", headers=auth_headers)

        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["deleted"] is True
        assert body["files_trashed"] == 2
        # Index rows trashed, library row gone...
        assert _external_files(db_session) == []
        db_session.expunge_all()
        assert db_session.get(ExternalLibrary, lib_id) is None
        # ...NAS files untouched.
        assert p1.exists() and p2.exists()

    def test_delete_library_succeeds_when_an_indexed_file_is_already_trashed(
        self, tmp_path: Path, client, db_session: Session, auth_headers: dict
    ) -> None:
        use_local_storage(tmp_path)
        _enable_feature(db_session)
        nas = tmp_path / "nas"
        p1 = _drop_gcode(nas, "a.gcode", marker="a")
        p2 = _drop_gcode(nas, "b.gcode", marker="b")
        lib = build_external_library(db_session, nas, name="nas")
        lib_id = lib.id
        external_library.scan_library(lib_id)
        already_trashed, still_live = _external_files(db_session)
        already_trashed.deleted_at = utcnow()
        db_session.add(already_trashed)
        db_session.commit()
        trashed_id, live_id = already_trashed.id, still_live.id

        resp = client.delete(f"/api/v1/libraries/{lib_id}", headers=auth_headers)

        assert resp.status_code == 200, resp.text
        assert resp.json()["files_trashed"] == 1
        db_session.expunge_all()
        assert db_session.get(ExternalLibrary, lib_id) is None
        # The earlier trash entry keeps its row, detached from the removed library.
        earlier = db_session.get(File, trashed_id)
        assert earlier.deleted_at is not None
        assert earlier.external_library_id is None
        assert db_session.get(File, live_id).deleted_at is not None
        assert p1.exists() and p2.exists()


class TestScanNow:
    def test_scanned_roots_remain_listed_after_overlapping_vault_upload(
        self, tmp_path: Path, client, db_session: Session, auth_headers: dict
    ) -> None:
        """Separate DB rows from API projection when a bulk folder name overlaps."""
        import trimesh

        use_local_storage(tmp_path)
        _enable_feature(db_session)
        nas = tmp_path / "nas"
        for folder, size in (("Christine", 10), ("Pegboard", 12)):
            path = nas / folder / "part.stl"
            path.parent.mkdir(parents=True)
            path.write_bytes(
                trimesh.creation.box(extents=(size, 10, 10)).export(file_type="stl")
            )
        library = build_external_library(db_session, nas, name="nas")
        external_library.scan_library(library.id)
        db_session.expire_all()
        original_roots = {
            row.name: row.id
            for row in db_session.exec(
                select(Collection).where(Collection.parent_id == None)  # noqa: E711
            ).all()
        }
        assert {"Christine", "Pegboard"} <= original_roots.keys()
        existing = db_session.exec(select(Model).where(Model.name == "part")).all()
        existing_ids = {row.id for row in existing}
        existing_file_ids = {row.id for row in _external_files(db_session)}

        uploaded = client.post(
            "/api/v1/ingest/model",
            headers=auth_headers,
            files={
                "file": (
                    "new.stl",
                    trimesh.creation.box(extents=(14, 10, 10)).export(file_type="stl"),
                    "model/stl",
                )
            },
            data={"model_name": "new", "collection": "Models/Christine"},
        )
        assert uploaded.status_code == 202, uploaded.text
        from tests.integration.api.v1._ingest_assertions import drain_work

        drain_work()
        job = client.get(
            f"/api/v1/jobs/{uploaded.json()['job_id']}", headers=auth_headers
        )
        assert job.json()["state"] == "completed", job.text

        db_session.expire_all()
        after_roots = {
            row.name: row.id
            for row in db_session.exec(
                select(Collection).where(Collection.parent_id == None)  # noqa: E711
            ).all()
        }
        api_roots = {
            row["name"]: row["id"]
            for row in client.get("/api/v1/collections", headers=auth_headers).json()
            if row["parent_id"] is None
        }
        assert {"Christine", "Pegboard", "Models"} <= after_roots.keys()
        assert api_roots == after_roots
        assert {name: after_roots[name] for name in original_roots} == original_roots
        assert existing_ids <= {row.id for row in db_session.exec(select(Model)).all()}
        assert existing_file_ids <= {row.id for row in _external_files(db_session)}

    def test_scan_now_queues_job(
        self,
        tmp_path: Path,
        client,
        db_session: Session,
        auth_headers: dict,
        work_engine,
    ) -> None:
        use_local_storage(tmp_path)
        _enable_feature(db_session)
        nas = tmp_path / "nas"
        _drop_gcode(nas, "a.gcode")
        lib = build_external_library(db_session, nas, name="nas")

        resp = client.post(f"/api/v1/libraries/{lib.id}/scan", headers=auth_headers)
        assert resp.status_code == 202, resp.text
        work_engine.drain()
        job = client.get(f"/api/v1/jobs/{resp.json()['job_id']}", headers=auth_headers)
        assert job.status_code == 200
        assert job.json()["state"] == "completed", job.json()

    def test_coalesces_onto_the_scan_that_is_already_running(
        self,
        tmp_path: Path,
        client,
        db_session: Session,
        auth_headers: dict,
        make_job,
    ) -> None:
        use_local_storage(tmp_path)
        _enable_feature(db_session)
        nas = tmp_path / "nas"
        _drop_gcode(nas, "a.gcode")
        lib = build_external_library(db_session, nas, name="nas")
        running = make_job(
            kind=JobKind.SOURCES_SCAN,
            state=JobState.RUNNING,
            subject=f"library/{lib.id}",
        )

        resp = client.post(f"/api/v1/libraries/{lib.id}/scan", headers=auth_headers)

        # A scan of a large NAS folder takes minutes, so clicking "scan" again
        # while one is running is the common case, not an edge one. The caller
        # gets the running job's id rather than a second scan of the same tree.
        assert resp.status_code == 202, resp.text
        assert resp.json()["job_id"] == running.id

    def test_records_a_request_the_running_scan_has_not_taken(
        self,
        tmp_path: Path,
        client,
        db_session: Session,
        auth_headers: dict,
        make_job,
    ) -> None:
        use_local_storage(tmp_path)
        _enable_feature(db_session)
        nas = tmp_path / "nas"
        _drop_gcode(nas, "a.gcode")
        lib = build_external_library(db_session, nas, name="nas")
        make_job(
            kind=JobKind.SOURCES_SCAN,
            state=JobState.RUNNING,
            subject=f"library/{lib.id}",
        )

        client.post(f"/api/v1/libraries/{lib.id}/scan", headers=auth_headers)

        # Coalescing must not drop the click: the next scan takes the request.
        db_session.refresh(lib)
        assert lib.scan_requested_at is not None

    def test_starts_a_new_scan_despite_a_claim_left_by_a_killed_process(
        self, tmp_path: Path, client, db_session: Session, auth_headers: dict
    ) -> None:
        use_local_storage(tmp_path)
        _enable_feature(db_session)
        nas = tmp_path / "nas"
        _drop_gcode(nas, "a.gcode")
        lib = build_external_library(db_session, nas, name="nas")
        lib.scan_claim_token = "left-behind-by-a-killed-process"
        lib.scan_claim_expires_at = utcnow() - timedelta(minutes=1)
        lib.scan_job_id = "abandoned-job"
        db_session.add(lib)
        db_session.commit()

        resp = client.post(f"/api/v1/libraries/{lib.id}/scan", headers=auth_headers)

        # Otherwise a process killed mid-scan would lock the library out of
        # scanning until somebody edited the database by hand.
        assert resp.status_code == 202, resp.text
        assert resp.json()["job_id"] != "abandoned-job"

    def test_scan_now_unknown_library_404(
        self, client, db_session: Session, auth_headers: dict
    ) -> None:
        _enable_feature(db_session)
        resp = client.post("/api/v1/libraries/999999/scan", headers=auth_headers)
        assert resp.status_code == 404
        assert resp.json()["detail"] == "library_not_found"

    def test_scan_via_api_runs_background_job_to_completion(
        self,
        tmp_path: Path,
        client,
        db_session: Session,
        auth_headers: dict,
        work_engine,
    ) -> None:
        """Full round trip: create a library over HTTP, trigger a scan, and confirm
        the background job completes and the folder is indexed."""
        use_local_storage(tmp_path)
        _enable_feature(db_session)
        nas = tmp_path / "nas"
        _drop_gcode(nas / "parts", "alpha.gcode", marker="a")
        _drop_gcode(nas, "beta.gcode", marker="b")

        created = client.post(
            "/api/v1/libraries",
            headers=auth_headers,
            json={"name": "nas", "root_path": str(nas)},
        )
        assert created.status_code == 201, created.text
        lib_id = created.json()["id"]

        scan = client.post(f"/api/v1/libraries/{lib_id}/scan", headers=auth_headers)
        assert scan.status_code == 202, scan.text
        job_id = scan.json()["job_id"]

        work_engine.drain()
        job = jobs.get(job_id)
        assert job is not None
        assert job.state == "completed"
        assert job.result["added"] == 2

        files = _external_files(db_session)
        assert len(files) == 2
        assert all(f.external_library_id == lib_id for f in files)
        # Persisted scan summary is surfaced on the library read model.
        listed = client.get("/api/v1/libraries", headers=auth_headers).json()
        assert listed[0]["last_scan_status"] == "ok"
        assert listed[0]["last_scan_summary"]["added"] == 2


class TestScanPath:
    def test_scan_path_queues_job_for_subfolder(
        self,
        tmp_path: Path,
        client,
        db_session: Session,
        auth_headers: dict,
        work_engine,
    ) -> None:
        use_local_storage(tmp_path)
        _enable_feature(db_session)
        nas = tmp_path / "nas"
        _drop_gcode(nas / "functional", "bracket.gcode")
        lib = build_external_library(db_session, nas, name="nas")

        resp = client.post(
            f"/api/v1/libraries/{lib.id}/scan-path",
            headers=auth_headers,
            json={"path": "functional"},
        )
        assert resp.status_code == 202, resp.text
        work_engine.drain()
        job = client.get(f"/api/v1/jobs/{resp.json()['job_id']}", headers=auth_headers)
        assert job.status_code == 200
        assert job.json()["state"] == "completed", job.json()

    def test_scan_path_unknown_library_404(
        self, client, db_session: Session, auth_headers: dict
    ) -> None:
        _enable_feature(db_session)
        resp = client.post(
            "/api/v1/libraries/999999/scan-path",
            headers=auth_headers,
            json={"path": "x"},
        )
        assert resp.status_code == 404
        assert resp.json()["detail"] == "library_not_found"

    def test_scan_path_rejects_traversal_outside_root(
        self, tmp_path: Path, client, db_session: Session, auth_headers: dict
    ) -> None:
        _enable_feature(db_session)
        nas = tmp_path / "nas"
        nas.mkdir()
        (tmp_path / "outside").mkdir()
        lib = build_external_library(db_session, nas, name="nas")

        resp = client.post(
            f"/api/v1/libraries/{lib.id}/scan-path",
            headers=auth_headers,
            json={"path": "../outside"},
        )
        assert resp.status_code == 400
        assert resp.json()["detail"] == "path_outside_library_root"

    def test_scan_path_rejects_missing_subfolder(
        self, tmp_path: Path, client, db_session: Session, auth_headers: dict
    ) -> None:
        _enable_feature(db_session)
        nas = tmp_path / "nas"
        nas.mkdir()
        lib = build_external_library(db_session, nas, name="nas")

        resp = client.post(
            f"/api/v1/libraries/{lib.id}/scan-path",
            headers=auth_headers,
            json={"path": "does-not-exist"},
        )
        assert resp.status_code == 400
        assert resp.json()["detail"] == "path_missing_or_unreadable"


class TestOverlapGuards:
    """A root that overlaps something PrintStash owns is refused."""

    def test_refuses_a_root_that_contains_another_external_library(
        self, client: TestClient, db_session: Session, tmp_path: Path, auth_headers
    ) -> None:
        use_local_storage(tmp_path)
        _enable_feature(db_session)
        inner = tmp_path / "nas" / "inner"
        inner.mkdir(parents=True)
        build_external_library(db_session, inner, name="nas")

        response = client.post(
            "/api/v1/libraries",
            headers=auth_headers,
            json={"name": "outer", "root_path": str(tmp_path / "nas")},
        )

        # A scan of the outer root would walk the inner one and index it twice,
        # and a write-back would then have two owners for the same bytes.
        assert response.status_code == 400, response.text

    def test_refuses_a_root_that_contains_the_database_file(
        self, client: TestClient, db_session: Session, tmp_path: Path, auth_headers
    ) -> None:
        use_local_storage(tmp_path)
        _enable_feature(db_session)
        database = tmp_path / "nas" / "printstash.sqlite"
        database.parent.mkdir(parents=True, exist_ok=True)
        database.write_bytes(b"")
        _overlay["db_url"] = f"sqlite:///{database}"

        response = client.post(
            "/api/v1/libraries",
            headers=auth_headers,
            json={"name": "over-db", "root_path": str(tmp_path / "nas")},
        )

        # Indexing the database as if a user had put it there, and then writing
        # back over it, is how a library eats itself.
        assert response.status_code == 400, response.text


class TestToRead:
    """Serialising a library row the scanner may have left in a bad state."""

    def test_reports_no_summary_for_a_row_holding_unparseable_json(
        self, tmp_path: Path, db_session: Session
    ) -> None:
        nas = tmp_path / "nas"
        nas.mkdir()
        library = build_external_library(db_session, nas, name="nas")
        library.last_scan_summary = "{not valid json"
        db_session.add(library)
        db_session.commit()

        read = _to_read(library)

        # The summary is a JSON blob written by a scan; a crash mid-write leaves
        # a truncated one. Raising here would 500 the whole libraries listing
        # over a cosmetic field, locking the user out of the page that would let
        # them rescan and fix it.
        assert read.last_scan_summary is None


@pytest.fixture
def source_edit_resource(client, auth_headers, db_session, tmp_path):
    _enable_feature(db_session)
    row = build_external_library(
        db_session, tmp_path / "edit-source", name="Editable source"
    )
    response = client.get("/api/v1/libraries", headers=auth_headers)
    assert response.status_code == 200
    return next(item for item in response.json() if item["id"] == row.id)


def _source_base(row):
    return {
        "X-PrintStash-Edit-Contract": "conditional-v1",
        "If-Match": f'"library-source-{row["id"]}-e{row["edit_epoch"]}-v{row["edit_version"]}"',
    }


class TestConditionalSourceEditing:
    def test_publishes_a_source_editing_base(self, source_edit_resource):
        assert len(source_edit_resource["edit_epoch"]) == 32
        assert source_edit_resource["edit_version"] > 0

    def test_accepts_a_captured_source_edit(
        self, client, auth_headers, source_edit_resource
    ):
        row = source_edit_resource
        response = client.patch(
            f"/api/v1/libraries/{row['id']}",
            headers={**auth_headers, **_source_base(row)},
            json={"name": "Accepted"},
        )
        assert response.status_code == 200, response.text
        saved = response.json()
        assert saved["name"] == "Accepted"
        assert saved["edit_epoch"] == row["edit_epoch"]
        assert saved["edit_version"] > row["edit_version"]
        assert response.headers["etag"] == _source_base(saved)["If-Match"]

    def test_rejects_a_stale_source_edit(
        self, client, auth_headers, source_edit_resource
    ):
        row = source_edit_resource
        path = f"/api/v1/libraries/{row['id']}"
        headers = {**auth_headers, **_source_base(row)}
        assert (
            client.patch(path, headers=headers, json={"name": "Winner"}).status_code
            == 200
        )
        rejected = client.patch(path, headers=headers, json={"name": "Stale"})
        assert rejected.status_code == 412, rejected.text
        assert rejected.json()["detail"] == "edit_conflict"
        assert (
            client.get("/api/v1/libraries", headers=auth_headers).json()[0]["name"]
            == "Winner"
        )

    @pytest.mark.parametrize(
        "base", [None, "*", '"wrong-aggregate-e' + "a" * 32 + '-v1"']
    )
    def test_requires_the_opted_in_source_base(
        self, client, auth_headers, source_edit_resource, base
    ):
        row = source_edit_resource
        headers = {**auth_headers, "X-PrintStash-Edit-Contract": "conditional-v1"}
        if base is not None:
            headers["If-Match"] = base
        response = client.patch(
            f"/api/v1/libraries/{row['id']}", headers=headers, json={"name": "Refused"}
        )
        assert response.status_code == (428 if base is None else 412)
        assert (
            client.get("/api/v1/libraries", headers=auth_headers).json()[0]["name"]
            == row["name"]
        )

    def test_detects_a_legacy_source_write(
        self, client, auth_headers, source_edit_resource
    ):
        row = source_edit_resource
        path = f"/api/v1/libraries/{row['id']}"
        assert (
            client.patch(
                path, headers=auth_headers, json={"name": "Legacy"}
            ).status_code
            == 200
        )
        response = client.patch(
            path, headers={**auth_headers, **_source_base(row)}, json={"enabled": False}
        )
        assert response.status_code == 412

    def test_preserves_the_source_base_on_invalid_input(
        self, client, auth_headers, source_edit_resource
    ):
        row = source_edit_resource
        headers = {**auth_headers, **_source_base(row)}
        path = f"/api/v1/libraries/{row['id']}"
        response = client.patch(
            path, headers=headers, json={"scan_schedule": "invalid"}
        )
        assert response.status_code == 400
        current = client.get("/api/v1/libraries", headers=auth_headers).json()[0]
        assert _source_base(current) == _source_base(row)
        assert (
            client.patch(path, headers=headers, json={"name": "Valid"}).status_code
            == 200
        )

    def test_ignores_scanner_telemetry_for_editing(
        self, client, auth_headers, source_edit_resource, db_session
    ):
        row = source_edit_resource
        current = db_session.get(ExternalLibrary, row["id"])
        current.last_scanned_at = utcnow()
        current.last_scan_summary = '{"added": 1}'
        current.fs_kind = "network"
        db_session.add(current)
        db_session.commit()
        response = client.patch(
            f"/api/v1/libraries/{row['id']}",
            headers={**auth_headers, **_source_base(row)},
            json={"name": "Still valid"},
        )
        assert response.status_code == 200

    @pytest.mark.parametrize("replacement", ["database", "row"])
    def test_rejects_replaced_source_history(
        self, client, auth_headers, source_edit_resource, db_session, replacement
    ):
        from uuid import uuid4

        from app.db.models import LibraryRevision

        row = source_edit_resource
        if replacement == "database":
            current = db_session.get(LibraryRevision, 1)
            current.epoch = uuid4().hex
        else:
            current = db_session.get(ExternalLibrary, row["id"])
            root = current.root_path
            db_session.delete(current)
            db_session.commit()
            current = build_external_library(db_session, root, id=row["id"])
        db_session.add(current)
        db_session.commit()
        response = client.patch(
            f"/api/v1/libraries/{row['id']}",
            headers={**auth_headers, **_source_base(row)},
            json={"name": "Rejected"},
        )
        assert response.status_code == 412


class TestRediscoverSource:
    def test_unblocked_file_needs_no_tombstone_change(
        self, client, auth_headers, db_session, tmp_path
    ):
        _enable_feature(db_session)
        library = build_external_library(db_session, tmp_path)
        response = client.post(
            f"/api/v1/libraries/{library.id}/rediscover",
            json={"source_key": "part.stl"},
            headers=auth_headers,
        )
        assert response.status_code == 200, response.text
        assert response.json() == {"cleared": False}

    def test_a_rediscovered_model_inside_an_unchanged_archive_returns(
        self, client, auth_headers, db_session, tmp_path
    ):
        from app.db.models import (
            ExternalLibraryArchiveMode,
            ExternalLibraryTombstone,
            File,
        )
        from tests.factories.content import zip_bytes

        use_local_storage(tmp_path)
        _enable_feature(db_session)
        root = tmp_path / "nas"
        root.mkdir()
        (root / "kit.zip").write_bytes(zip_bytes({"a.stl": CUBE_STL}))
        library = build_external_library(
            db_session, root, archive_mode=ExternalLibraryArchiveMode.INDEX
        )
        external_library.scan_library(library.id)
        row = db_session.exec(
            select(File).where(File.source_key == "kit.zip/a.stl")
        ).one()
        db_session.add(
            ExternalLibraryTombstone(library_id=library.id, source_key="kit.zip/a.stl")
        )
        db_session.delete(row)
        db_session.commit()
        external_library.scan_library(library.id)

        response = client.post(
            f"/api/v1/libraries/{library.id}/rediscover",
            json={"source_key": "kit.zip/a.stl"},
            headers=auth_headers,
        )
        external_library.scan_library(library.id)

        assert response.json() == {"cleared": True}
        db_session.expire_all()
        assert db_session.exec(
            select(File.source_key).where(File.is_external, live(File))
        ).all() == ["kit.zip/a.stl"]


class TestReadOnlyBinding:
    def test_a_read_only_source_with_a_missing_root_reports_it(
        self, tmp_path: Path, client, db_session: Session, auth_headers: dict
    ) -> None:
        _enable_feature(db_session)
        build_external_library(db_session, tmp_path / "unmounted")

        listed = client.get("/api/v1/libraries", headers=auth_headers).json()

        assert (listed[0]["binding_state"], listed[0]["binding_reason"]) == (
            "missing",
            "root_path_missing",
        )

    def test_a_read_only_source_ignores_a_damaged_marker(
        self, tmp_path: Path, client, db_session: Session, auth_headers: dict
    ) -> None:
        _enable_feature(db_session)
        root = tmp_path / "nas"
        root.mkdir()
        (root / root_markers.ROOT_MARKER_FILENAME).write_text("{", encoding="utf-8")
        build_external_library(db_session, root)

        listed = client.get("/api/v1/libraries", headers=auth_headers).json()

        assert listed[0]["binding_state"] == "bound"

    def test_scanning_a_read_only_source_with_a_missing_root_is_refused(
        self, tmp_path: Path, client, db_session: Session, auth_headers: dict
    ) -> None:
        _enable_feature(db_session)
        lib = build_external_library(db_session, tmp_path / "unmounted")

        response = client.post(f"/api/v1/libraries/{lib.id}/scan", headers=auth_headers)

        assert (response.status_code, response.json()["detail"]) == (
            409,
            "root_path_missing",
        )


class TestArchiveMode:
    """A source lists its archive files only once an administrator asks (#635)."""

    def test_a_new_source_ignores_archives(
        self, tmp_path: Path, client: TestClient, db_session: Session, auth_headers
    ) -> None:
        _enable_feature(db_session)
        root = tmp_path / "nas"
        root.mkdir()

        response = client.post(
            "/api/v1/libraries",
            headers=auth_headers,
            json={"name": "nas", "root_path": str(root)},
        )

        assert response.json()["archive_mode"] == "ignore"

    def test_creates_a_source_that_lists_archives(
        self, tmp_path: Path, client: TestClient, db_session: Session, auth_headers
    ) -> None:
        _enable_feature(db_session)
        root = tmp_path / "nas"
        root.mkdir()

        response = client.post(
            "/api/v1/libraries",
            headers=auth_headers,
            json={"name": "nas", "root_path": str(root), "archive_mode": "list"},
        )

        assert response.json()["archive_mode"] == "list"

    def test_listing_archives_asks_for_a_scan(
        self, tmp_path: Path, client: TestClient, db_session: Session, auth_headers
    ) -> None:
        _enable_feature(db_session)
        library = build_external_library(db_session, tmp_path)

        response = client.patch(
            f"/api/v1/libraries/{library.id}",
            headers=auth_headers,
            json={"archive_mode": "list"},
        )

        assert response.json()["archive_mode"] == "list"
        db_session.refresh(library)
        assert library.scan_requested_at is not None

    def test_ignoring_archives_drops_their_listing(
        self,
        tmp_path: Path,
        client: TestClient,
        db_session: Session,
        auth_headers,
        make_source_archive,
    ) -> None:
        from app.db.models import ExternalLibraryArchiveMode, SourceArchive

        _enable_feature(db_session)
        library = build_external_library(
            db_session, tmp_path, archive_mode=ExternalLibraryArchiveMode.LIST
        )
        make_source_archive(library, "kit.zip")

        client.patch(
            f"/api/v1/libraries/{library.id}",
            headers=auth_headers,
            json={"archive_mode": "ignore"},
        )

        db_session.expire_all()
        assert db_session.exec(select(SourceArchive)).all() == []

    def test_indexing_archives_asks_for_a_scan(
        self, tmp_path: Path, client: TestClient, db_session: Session, auth_headers
    ) -> None:
        _enable_feature(db_session)
        library = build_external_library(db_session, tmp_path)

        response = client.patch(
            f"/api/v1/libraries/{library.id}",
            headers=auth_headers,
            json={"archive_mode": "index"},
        )

        assert response.json()["archive_mode"] == "index"
        db_session.refresh(library)
        assert library.scan_requested_at is not None

    def test_a_scan_reports_what_it_skipped_inside_archives(
        self, tmp_path: Path, client: TestClient, db_session: Session, auth_headers
    ) -> None:
        from app.db.models import ExternalLibraryArchiveMode
        from tests.factories.content import seven_zip_bytes, zip_bytes

        use_local_storage(tmp_path)
        _enable_feature(db_session)
        root = tmp_path / "nas"
        root.mkdir()
        locked = seven_zip_bytes({"secret.stl": b"solid s"}, password="pw")
        (root / "kit.zip").write_bytes(zip_bytes({"locked.7z": locked}))
        library = build_external_library(
            db_session, root, archive_mode=ExternalLibraryArchiveMode.INDEX
        )
        external_library.scan_library(library.id)

        response = client.get("/api/v1/libraries", headers=auth_headers)

        (listed,) = response.json()
        summary = listed["last_scan_summary"]
        assert summary["archive_skips"] == {"encrypted": 1}
        assert summary["archive_skip_sample"] == ["kit.zip/locked.7z: encrypted"]

    def test_ignoring_archives_removes_the_models_indexed_inside_them(
        self, tmp_path: Path, client: TestClient, db_session: Session, auth_headers
    ) -> None:
        from app.db.models import ExternalLibraryArchiveMode, File
        from tests.factories.content import zip_bytes

        use_local_storage(tmp_path)
        _enable_feature(db_session)
        root = tmp_path / "nas"
        root.mkdir()
        (root / "kit.zip").write_bytes(zip_bytes({"a.stl": CUBE_STL}))
        library = build_external_library(
            db_session, root, archive_mode=ExternalLibraryArchiveMode.INDEX
        )
        external_library.scan_library(library.id)
        assert db_session.exec(select(File).where(live(File), File.is_external)).all()

        client.patch(
            f"/api/v1/libraries/{library.id}",
            headers=auth_headers,
            json={"archive_mode": "ignore"},
        )
        external_library.scan_library(library.id)

        db_session.expire_all()
        assert (
            db_session.exec(select(File).where(live(File), File.is_external)).all()
            == []
        )

    def test_rejects_an_unknown_archive_mode(
        self, tmp_path: Path, client: TestClient, db_session: Session, auth_headers
    ) -> None:
        _enable_feature(db_session)
        library = build_external_library(db_session, tmp_path)

        response = client.patch(
            f"/api/v1/libraries/{library.id}",
            headers=auth_headers,
            json={"archive_mode": "extract"},
        )

        assert response.status_code == 422
