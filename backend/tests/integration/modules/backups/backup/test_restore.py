"""Pending restore evidence cannot authorize an unknown storage destination."""

import errno
import hashlib
import io
import json
import os
import sqlite3
from contextlib import closing
from dataclasses import replace
from datetime import timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import event
from sqlmodel import Session, col, delete, select

from app.bootstrap import work
from app.core.time import utcnow
from app.db.migrate import OrphanSchemaError, schema_is_current
from app.db.models import (
    ACTIVE_JOB_STATES,
    AuditLog,
    Job,
    JobKind,
    JobState,
    LibraryRevision,
    Model,
    PrintPhoto,
    RestoreMarker,
    StagingLease,
)
from app.modules.administration import audit
from app.modules.analytics.telemetry_archive import ARTIFACT
from app.modules.backups.backup import (
    catalogue,
    creation,
    downloads,
    restore,
    restore_journal,
    snapshot,
)
from app.modules.ingestion import staging_leases
from app.modules.library.model_views.browse import revision
from app.modules.slicing import staging
from app.modules.storage.storage_backend.contracts import UnavailableStorageBackend
from app.modules.storage.storage_backend.local import LocalStorageBackend
from app.modules.storage.storage_backend.runtime import bind_backend, get_backend
from app.runtime.maintenance import (
    RestoreConflictError,
    hold_restore_maintenance,
    restore_in_progress,
)
from tests.factories import (
    build_document,
    build_file,
    build_job,
    build_model,
    build_multipart_model,
    build_print_job,
    build_slice_request,
    build_stored_print_photo,
    build_user,
    publish_source_cover,
)
from tests.factories.meshes import box_stl
from tests.factories.slice_requests import mixed_plate
from tests.factories.slicing import slice_plan
from tests.integration._backup_harness import (
    BackupEnv,
    backup_admin_headers,
    change_archived_database,
    read_model_names,
    seed_model_with_blob,
)
from tests.integration._restore_interruption import Past, a_vault_with_a_past


def _stage_job_file(session, actor, path, kind, state, *, expired=False):
    job = build_job(session, owner=actor, kind=kind, state=state)
    path.write_bytes(b"staged file")
    lease = staging_leases.create_job_lease(
        session,
        job_id=job.id,
        owner_user_id=actor.id,
        path=path,
        size_bytes=path.stat().st_size,
        sha256=hashlib.sha256(path.read_bytes()).hexdigest(),
    )
    if expired:
        lease.expires_at = utcnow() - timedelta(hours=1)
    session.commit()


class TestStagedSlices:
    @pytest.mark.parametrize(
        "state", [JobState.COMPLETED, JobState.CANCELLED, JobState.FAILED]
    )
    def test_restores_around_idle_slice_files(self, backup_env, state):
        seed_model_with_blob(backup_env, name="Before", content=b"original")
        archive = creation.create_backup()
        seed_model_with_blob(backup_env, name="Later", content=b"later")
        preview = backup_env.root / "preview.gcode"
        with backup_env.new_session() as session:
            actor = build_user(session)
            _stage_job_file(session, actor, preview, JobKind.SLICING_SLICE, state)
            extra = staging.stage(actor, "body.stl", io.BytesIO(box_stl(5, 6, 8)))
            source = staging.resolve(actor, extra)

        restore.restore_backup(archive.id)

        assert read_model_names(backup_env) == ["Before"]
        assert preview.read_bytes() == b"staged file"
        assert source.read_bytes() == box_stl(5, 6, 8)

    @pytest.mark.parametrize("kind", [JobKind.SLICING_SLICE, JobKind.INGESTION_UPLOAD])
    @pytest.mark.parametrize("state", ACTIVE_JOB_STATES, ids=lambda state: state.value)
    def test_refuses_to_replace_an_active_job_input(self, backup_env, kind, state):
        archive = creation.create_backup()
        seed_model_with_blob(backup_env, name="Current", content=b"current")
        upload = backup_env.root / "incoming.gcode"
        with backup_env.new_session() as session:
            actor = build_user(session)
            _stage_job_file(session, actor, upload, kind, state, expired=True)

        with pytest.raises(RestoreConflictError, match="1 staging lease"):
            restore.restore_backup(archive.id)

        assert read_model_names(backup_env) == ["Current"]
        assert upload.read_bytes() == b"staged file"

    @pytest.mark.parametrize("state", ACTIVE_JOB_STATES, ids=lambda state: state.value)
    def test_refuses_to_replace_a_claimed_extra(self, backup_env, state):
        archive = creation.create_backup()
        with backup_env.new_session() as session:
            actor = build_user(session)
            source = build_file(
                session, build_model(session), filename="plate.stl", size_bytes=684
            )
            extra = staging.stage(actor, "part.stl", io.BytesIO(box_stl(5, 6, 8)))
            path = staging.resolve(actor, extra)
            plan = slice_plan(
                source.model_id, source.design_version_id, source.id, source.sha256
            )
            request = build_slice_request(
                session,
                actor,
                source,
                plan_json=mixed_plate(plan, extra).model_dump_json(),
            )
            session.get_one(Job, request.job_id).state = state
            session.get_one(StagingLease, extra.token).expires_at = (
                utcnow() - timedelta(hours=1)
            )
            session.commit()

        with pytest.raises(RestoreConflictError, match="1 staging lease"):
            restore.restore_backup(archive.id)

        assert path.read_bytes() == box_stl(5, 6, 8)

    @pytest.mark.parametrize("state", [JobState.QUEUED, JobState.FAILED])
    def test_retains_upload_protection_alongside_idle_previews(self, backup_env, state):
        archive = creation.create_backup()
        preview = backup_env.root / "preview.gcode"
        upload = backup_env.root / "upload.stl"
        with backup_env.new_session() as session:
            actor = build_user(session)
            _stage_job_file(
                session, actor, preview, JobKind.SLICING_SLICE, JobState.COMPLETED
            )
            _stage_job_file(session, actor, upload, JobKind.INGESTION_UPLOAD, state)

        with pytest.raises(RestoreConflictError, match="1 staging lease"):
            restore.restore_backup(archive.id)

        assert upload.read_bytes() == b"staged file"


class TestRecoveryDestination:
    @pytest.mark.parametrize("case", ["unknown-identity", "legacy-remote"])
    def test_refuses_recovery_without_current_destination_proof(self, backup_env, case):
        backup_id = "abc123"
        started = {
            "event": "started",
            "version": 2,
            "backup_id": backup_id,
            "operation_nonce": "a" * 64,
            "archive_sha256": "b" * 64,
            "provider_ref": "c" * 64,
        }
        if case == "unknown-identity":

            class UnknownIdentity(LocalStorageBackend):
                @property
                def endpoint_url(self):
                    raise OSError("provider configuration unavailable")

            bind_backend(UnknownIdentity())
            expected = "restore_storage_provider_unknown"
        else:
            started = {"event": "started", "version": 1, "backup_id": backup_id}
            bind_backend(UnavailableStorageBackend("remote provider unavailable"))
            expected = "restore_journal_mismatch"
        journal = backup_env.backup_dir / f".restore-{backup_id}.journal"
        content = json.dumps(started) + "\n"
        journal.write_text(content)
        database_before = backup_env.db_file.read_bytes()
        hold_restore_maintenance()

        with pytest.raises(RestoreConflictError, match=expected):
            restore.restore_backup(backup_id)

        assert journal.read_text() == content
        assert backup_env.db_file.read_bytes() == database_before
        assert restore_in_progress()


class TestRestoredLibraryAuthority:
    def test_marker_renews_both_stamps_without_relying_on_counters(
        self, backup_env: BackupEnv
    ) -> None:
        with backup_env.new_session() as session:
            authority = session.get_one(LibraryRevision, 1)
            authority.revision = 42
            authority.authorization_revision = 7
            session.commit()
            before = revision(session)
        restore_journal.stage_restore_marker(
            backup_env.db_file,
            "restore-epoch",
            operation_nonce="a" * 64,
            archive_sha256="b" * 64,
        )
        with backup_env.new_session() as session:
            after = revision(session)
            authority = session.get_one(LibraryRevision, 1)
            assert authority.revision == 42
            assert authority.authorization_revision == 7
            assert after.browse_revision != before.browse_revision
            assert after.authorization_revision != before.authorization_revision
            assert (
                session.exec(select(RestoreMarker)).one().backup_id == "restore-epoch"
            )

    def test_rolls_back_failed_marker_publication_atomically(
        self, backup_env: BackupEnv
    ) -> None:
        with backup_env.new_session() as session:
            session.add(
                RestoreMarker(
                    backup_id="previous",
                    operation_nonce="c" * 64,
                    archive_sha256="d" * 64,
                    state="database_active",
                )
            )
            session.commit()
            before = revision(session)

        def fail_after_flush(session: Session) -> None:
            session.flush()
            raise OSError("private marker commit failed")

        event.listen(Session, "before_commit", fail_after_flush)
        try:
            with pytest.raises(OSError, match="private marker commit failed"):
                restore_journal.stage_restore_marker(
                    backup_env.db_file,
                    "replacement",
                    operation_nonce="a" * 64,
                    archive_sha256="b" * 64,
                )
        finally:
            event.remove(Session, "before_commit", fail_after_flush)
        with backup_env.new_session() as session:
            assert revision(session) == before
            assert session.exec(select(RestoreMarker)).one().backup_id == "previous"

    def test_missing_revision_refuses_marker_publication(
        self, backup_env: BackupEnv
    ) -> None:
        with backup_env.new_session() as session:
            session.add(
                RestoreMarker(
                    backup_id="previous",
                    operation_nonce="c" * 64,
                    archive_sha256="d" * 64,
                    state="database_active",
                )
            )
            session.exec(delete(LibraryRevision))
            session.commit()
        with pytest.raises(RuntimeError, match="restore_library_revision_missing"):
            restore_journal.stage_restore_marker(
                backup_env.db_file,
                "replacement",
                operation_nonce="a" * 64,
                archive_sha256="b" * 64,
            )
        with backup_env.new_session() as session:
            assert session.get(LibraryRevision, 1) is None
            assert session.exec(select(RestoreMarker)).one().backup_id == "previous"

    def test_repeated_physical_restore_never_reuses_archived_epoch(
        self, backup_env: BackupEnv
    ) -> None:
        model_id, key = seed_model_with_blob(
            backup_env, name="Authority snapshot", content=b"snapshot"
        )
        with backup_env.new_session() as session:
            archived = revision(session)
        backup = creation.create_backup()
        epochs = {archived.browse_revision.split(":")[0]}
        for _ in range(2):
            Path(key).unlink()
            restore.restore_backup(backup.id)
            with backup_env.new_session() as session:
                current = revision(session)
                editing_epoch = session.get_one(Model, model_id).edit_epoch
            epoch = current.browse_revision.split(":")[0]
            assert editing_epoch == epoch
            assert epoch not in epochs
            assert current.authorization_revision.split(":")[0] == epoch
            epochs.add(epoch)
            assert Path(key).read_bytes() == b"snapshot"

    def test_post_swap_ack_retry_keeps_published_epoch(
        self, backup_env: BackupEnv, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        model_id, key = seed_model_with_blob(
            backup_env, name="Authority acknowledgement", content=b"ack"
        )
        with backup_env.new_session() as session:
            before = revision(session)
        backup = creation.create_backup()
        Path(key).unlink()
        append = restore_journal._append_restore_journal

        def fail_active_ack(path: Path, event: dict[str, object]) -> None:
            if event.get("event") == "database_active":
                raise OSError("lost active acknowledgement")
            append(path, event)

        monkeypatch.setattr(restore_journal, "_append_restore_journal", fail_active_ack)
        with pytest.raises(
            RestoreConflictError, match="restore_post_swap_recovery_required"
        ):
            restore.restore_backup(backup.id)
        with backup_env.new_session() as session:
            published = revision(session)
            published_editing = session.get_one(Model, model_id).edit_epoch
        assert (
            published.browse_revision.split(":")[0]
            != before.browse_revision.split(":")[0]
        )
        monkeypatch.setattr(restore_journal, "_append_restore_journal", append)
        monkeypatch.setattr(
            restore_journal,
            "stage_restore_marker",
            lambda *_args, **_kwargs: pytest.fail("published epoch rotated on retry"),
        )
        restore.restore_backup(backup.id)
        with backup_env.new_session() as session:
            assert revision(session) == published
            assert session.get_one(Model, model_id).edit_epoch == published_editing
        assert Path(key).read_bytes() == b"ack"
        assert not (backup_env.backup_dir / f".restore-{backup.id}.journal").exists()


class TestFullDisk:
    @pytest.mark.parametrize("written", [0, 40], ids=["nothing", "half-a-record"])
    @pytest.mark.parametrize("next_restore", ["same", "other"])
    def test_a_restore_works_once_there_is_room_again(
        self,
        backup_env: BackupEnv,
        monkeypatch: pytest.MonkeyPatch,
        written: int,
        next_restore: str,
    ) -> None:
        """Both in the process that met the full disk: nobody restarts anything."""
        seed_model_with_blob(backup_env, name="Bracket", content=b"solid")
        backups = {name: creation.create_backup().id for name in ("same", "other")}
        write = os.write

        def no_room(fd: int, data: bytes) -> int:
            if b'"event": "started"' in data:
                write(fd, data[:written])
                raise OSError(errno.ENOSPC, "No space left on device")
            return write(fd, data)

        with monkeypatch.context() as full:
            full.setattr(os, "write", no_room)
            with pytest.raises(OSError, match="No space left"):
                restore.restore_backup(backups["same"])
        assert not restore_in_progress()

        restore.restore_backup(backups[next_restore])

        assert not restore_in_progress()
        assert read_model_names(backup_env) == ["Bracket"]
        assert list(backup_env.backup_dir.glob(".restore-*")) == []

    @pytest.mark.parametrize(
        "record",
        [
            "started",
            pytest.param("cache_pinned", id="cache-pinned"),
        ],
    )
    def test_another_backup_works_after_a_record_that_was_not_synced(
        self, backup_env: BackupEnv, monkeypatch: pytest.MonkeyPatch, record: str
    ) -> None:
        """The whole record is in the file, but nothing had changed yet."""
        seed_model_with_blob(backup_env, name="Bracket", content=b"solid")
        first, other = (creation.create_backup() for _ in range(2))
        monkeypatch.setattr(
            catalogue,
            "get_backup",
            lambda backup_id, **_: replace(
                {first.id: first, other.id: other}[backup_id], location="s3"
            ),
        )
        monkeypatch.setattr(
            downloads, "download_backup_to_local", lambda meta: Path(meta.path)
        )
        owned = downloads.require_backup_archive_owned
        monkeypatch.setattr(
            downloads,
            "require_backup_archive_owned",
            lambda meta: owned(replace(meta, location="local")),
        )
        append = restore_journal._append_restore_journal

        def not_synced(path: Path, entry: dict[str, object]) -> None:
            append(path, entry)
            if entry["event"] == record:
                raise OSError(errno.ENOSPC, "No space left on device")

        with monkeypatch.context() as full:
            full.setattr(restore_journal, "_append_restore_journal", not_synced)
            with pytest.raises(OSError, match="No space left"):
                restore.restore_backup(first.id)
        assert not restore_in_progress()

        restore.restore_backup(other.id)

        assert not restore_in_progress()
        assert read_model_names(backup_env) == ["Bracket"]

    def test_a_file_created_before_the_swap_is_taken_back(
        self, backup_env: BackupEnv, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _, key = seed_model_with_blob(backup_env, name="Bracket", content=b"solid")
        backup_id = creation.create_backup().id
        blob = Path(key)
        blob.unlink()

        def no_room(*_arguments: object, **_options: object) -> None:
            assert blob.exists()
            raise OSError(errno.ENOSPC, "No space left on device")

        with monkeypatch.context() as full:
            full.setattr(restore_journal, "stage_restore_marker", no_room)
            with pytest.raises(OSError, match="No space left"):
                restore.restore_backup(backup_id)
        assert not blob.exists()

        restore.restore_backup(backup_id)

        assert not restore_in_progress()
        assert blob.read_bytes() == b"solid"


class TestFileLostWhileWaiting:
    def test_a_retry_that_replaces_it_can_be_interrupted_too(
        self, backup_env: BackupEnv, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _, key = seed_model_with_blob(backup_env, name="Bracket", content=b"solid")
        backup_id = creation.create_backup().id
        blob = Path(key)

        def die(_database: Path) -> None:
            raise KeyboardInterrupt

        with monkeypatch.context() as dying:
            dying.setattr(snapshot, "restore_database_from_path", die)
            for _attempt in range(2):
                blob.unlink()
                with pytest.raises(KeyboardInterrupt):
                    restore.restore_backup(backup_id)
                assert blob.read_bytes() == b"solid"

        restore.restore_backup(backup_id)

        assert not restore_in_progress()
        assert read_model_names(backup_env) == ["Bracket"]
        assert blob.read_bytes() == b"solid"


class TestFileDamagedByAPowerCut:
    @pytest.mark.parametrize("damaged", [b"", bytes(5)], ids=["empty", "zeroes"])
    def test_works_once_the_named_file_is_moved_aside(
        self,
        backup_env: BackupEnv,
        caplog: pytest.LogCaptureFixture,
        damaged: bytes,
    ) -> None:
        _, key = seed_model_with_blob(backup_env, name="Bracket", content=b"solid")
        backup_id = creation.create_backup().id
        blob = Path(key)
        blob.write_bytes(damaged)

        with pytest.raises(RestoreConflictError, match="restore_destination_exists"):
            restore.restore_backup(backup_id)
        assert not restore_in_progress()
        assert key in caplog.text

        blob.rename(backup_env.root / "aside.stl")
        restore.restore_backup(backup_id)
        assert blob.read_bytes() == b"solid"


class TestRestoredTelemetry:
    def test_a_ledger_lost_after_staging_clears_nothing(
        self, backup_env: BackupEnv, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        vault = a_vault_with_a_past(backup_env, Past.BLOBS_LOST)
        live = vault.contents().telemetry
        swap = snapshot.restore_database_from_path

        def lose_the_ledger(database: Path) -> None:
            swap(database)
            (database.parent / ARTIFACT).unlink()

        with monkeypatch.context() as losing:
            losing.setattr(snapshot, "restore_database_from_path", lose_the_ledger)
            with pytest.raises(
                RestoreConflictError, match="restore_post_swap_recovery_required"
            ):
                vault.restore()
        assert restore_in_progress()
        assert vault.contents().telemetry == live

        vault.restore()

        assert not restore_in_progress()
        restored = vault.contents().telemetry
        assert len(restored) == 1
        assert restored != live


class TestRestoreOutcome:
    def test_reports_a_restore_that_only_had_its_journal_left(
        self, backup_env: BackupEnv, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        backup = creation.create_backup()

        def die(_path: Path) -> None:
            raise KeyboardInterrupt

        with monkeypatch.context() as dying:
            dying.setattr(restore_journal, "remove_restore_journal", die)
            with pytest.raises(KeyboardInterrupt):
                restore.restore_backup(backup.id)

        restore.restore_backup(backup.id)

        with backup_env.new_session() as session:
            actions = session.exec(select(AuditLog.action).order_by(col(AuditLog.id)))
            assert actions.all()[-1] == "restore.complete"

    def test_a_finished_restore_succeeds_without_room_for_its_audit_row(
        self,
        backup_env: BackupEnv,
        client: TestClient,
        monkeypatch: pytest.MonkeyPatch,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        """Otherwise the answer is a failure, and the work it holds never resumes."""
        headers = backup_admin_headers(backup_env)
        backup = creation.create_backup()
        resumed: list[str] = []
        monkeypatch.setattr(work, "after_restore", lambda: resumed.append("work"))
        record = audit.record

        def no_room(session: Session, *, action: str, **fields: object) -> None:
            if action == "restore.complete":
                raise sqlite3.OperationalError("database or disk is full")
            record(session, action=action, **fields)

        monkeypatch.setattr(audit, "record", no_room)

        answer = client.post(f"/api/v1/backups/{backup.id}/restore", headers=headers)

        assert answer.status_code == 200, answer.text
        assert resumed == ["work"]
        assert f"restore of {backup.id} finished without its audit row" in caplog.text


class TestRestoredEditingIdentity:
    @pytest.mark.parametrize(
        ("factory", "endpoint", "method"),
        [
            (build_model, "models", "patch"),
            (build_multipart_model, "multipart-models", "patch"),
            (build_document, "documents", "put"),
        ],
        ids=["model", "multipart", "document"],
    )
    def test_rejects_a_draft_from_the_previous_restored_history(
        self, backup_env, client, factory, endpoint, method
    ):
        headers = backup_admin_headers(backup_env)
        with backup_env.new_session() as session:
            row = factory(session, name="Archived content")
            row_id = row.id
        path = f"/api/v1/{endpoint}/{row_id}"
        backup = creation.create_backup()
        previous = client.request(
            method, path, headers=headers, json={"name": "Previous history"}
        )
        assert previous.status_code == 200, previous.text
        old_tag = previous.headers["etag"]
        old_version = previous.json()["edit_version"]

        restore.restore_backup(backup.id)
        signed_in = client.post(
            "/api/v1/auth/login",
            json={"username": "backup-admin", "password": "Password123"},
        )
        assert signed_in.status_code == 200, signed_in.text
        headers = {"Authorization": f"Bearer {signed_in.json()['access_token']}"}
        current = client.request(
            method, path, headers=headers, json={"name": "Restored history"}
        )
        assert current.status_code == 200, current.text
        # Exercise an actual integer collision, not an ordinary version conflict.
        assert current.json()["edit_version"] == old_version
        rejected = client.request(
            method,
            path,
            headers={
                **headers,
                "If-Match": old_tag,
                "X-PrintStash-Edit-Contract": "conditional-v1",
            },
            json={"name": "Stale draft"},
        )

        assert rejected.status_code == 412, rejected.text
        assert client.get(path, headers=headers).json()["name"] == "Restored history"


class TestArchiveWithoutRevision:
    """A vault built by an old startup carries no revision, and neither does its backup."""

    @staticmethod
    def _archive(env: BackupEnv, *statements: str) -> str:
        backup = creation.create_backup()

        def change(database: Path) -> None:
            with closing(sqlite3.connect(database)) as connection, connection:
                for statement in ("DROP TABLE alembic_version", *statements):
                    connection.execute(statement)

        change_archived_database(env, backup, change)
        return backup.id

    def test_restores_a_complete_schema(self, backup_env: BackupEnv) -> None:
        _, key = seed_model_with_blob(backup_env, name="Bracket", content=b"solid")
        backup_id = self._archive(backup_env)
        Path(key).unlink()

        restore.restore_backup(backup_id)

        assert read_model_names(backup_env) == ["Bracket"]
        assert Path(key).read_bytes() == b"solid"
        assert schema_is_current(f"sqlite:///{backup_env.db_file}")

    def test_refuses_an_incomplete_schema(self, backup_env: BackupEnv) -> None:
        seed_model_with_blob(backup_env, name="Bracket", content=b"solid")
        backup_id = self._archive(backup_env, "DROP INDEX ix_files_sha256")
        seed_model_with_blob(backup_env, name="Later", content=b"later")

        with pytest.raises(OrphanSchemaError, match="missing index ix_files_sha256"):
            restore.restore_backup(backup_id)

        assert read_model_names(backup_env) == ["Bracket", "Later"]


class TestPrintPhotoRestore:
    def test_restores_the_photos_of_a_print(self, backup_env: BackupEnv) -> None:
        with backup_env.new_session() as session:
            job = build_print_job(
                session, build_file(session, build_model(session), external=True)
            )
            photo = build_stored_print_photo(session, get_backend(), job)
            key = get_backend().print_photo_key(photo.job_id, photo.filename)
            photo_id = photo.id
        expected = get_backend().read_bytes(key)
        archive = creation.create_backup()
        Path(key).unlink()

        restore.restore_backup(archive.id)

        assert get_backend().read_bytes(key) == expected
        with backup_env.new_session() as session:
            assert session.get_one(PrintPhoto, photo_id).sha256 == photo.sha256


class TestGalleryRestore:
    def test_restores_every_gallery_image_from_backup(self, backup_env):
        import io
        from pathlib import Path

        from PIL import Image
        from sqlmodel import select

        from app.db.models import ModelSourceCover
        from app.modules.backups.backup import creation, restore
        from app.modules.storage.storage_backend.runtime import get_backend
        from tests.factories import build_model, build_provenance_source

        expected = {}
        with backup_env.new_session() as session:
            model = build_model(session)
            source = build_provenance_source(session, model)
            source_id = source.id
            for position, color in enumerate(("red", "green", "blue")):
                buffer = io.BytesIO()
                Image.new("RGB", (16, 16), color).save(buffer, "PNG")
                cover = publish_source_cover(
                    session,
                    get_backend(),
                    provenance_source_id=source_id,
                    actor_id=None,
                    data=buffer.getvalue(),
                    content_type="image/png",
                    position=position,
                )
                session.commit()
                expected[cover.storage_key] = get_backend().read_bytes(
                    cover.storage_key
                )
        archive = creation.create_backup()
        for key in expected:
            Path(key).unlink()
        restore.restore_backup(archive.id)
        with backup_env.new_session() as session:
            images = session.exec(
                select(ModelSourceCover).where(
                    ModelSourceCover.provenance_source_id == source_id
                )
            ).all()
            assert {image.storage_key for image in images} == set(expected)
        assert {key: get_backend().read_bytes(key) for key in expected} == expected
