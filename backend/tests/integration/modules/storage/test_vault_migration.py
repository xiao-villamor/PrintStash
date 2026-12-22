"""Verified migration isolation and generation contracts."""

from functools import partial
from pathlib import Path

import pytest

from app.core.config import _overlay
from app.modules.storage.storage_backend.local import LocalStorageBackend
from app.runtime.maintenance import inspect_migration_recovery


@pytest.fixture
def migration_disk_db(tmp_path):
    """Concurrent writers use production WAL, not shared-cache table locks."""
    from sqlalchemy import event
    from sqlmodel import SQLModel, create_engine

    from app.db.session import (
        SQLiteSessionFactory,
        _set_sqlite_pragmas,
        get_session_factory,
        override_session_factory,
    )

    previous = get_session_factory()
    engine = create_engine(
        f"sqlite:///{tmp_path / 'migration.sqlite'}",
        connect_args={"check_same_thread": False},
    )
    event.listen(engine, "connect", _set_sqlite_pragmas)
    SQLModel.metadata.create_all(engine)
    override_session_factory(SQLiteSessionFactory(engine))
    try:
        yield
    finally:
        override_session_factory(previous)
        engine.dispose()


@pytest.fixture
def migration_owner(db_session, tmp_path, monkeypatch):
    from app.modules.storage.storage_backend.runtime import bind_backend
    from tests._env import use_local_storage

    use_local_storage(tmp_path)
    bind_backend(LocalStorageBackend())
    from app.db.session import get_session_factory
    from app.modules.storage import vault_migration
    from app.modules.storage.storage_backend import generations
    from app.runtime.maintenance import end_restore_maintenance
    from tests.factories import build_user

    monkeypatch.setattr(generations, "_epoch", "0")
    actor = build_user(db_session, superuser=True)
    owner = vault_migration.VaultMigrations(get_session_factory())

    def verified(*_args, **_kwargs):
        return {"archive_sha256": "verified"}

    monkeypatch.setattr(
        owner,
        "preflight",
        partial(owner.preflight, actor_id=actor.id, verify_backup=verified),
    )
    for operation in ("cutover", "cleanup"):
        monkeypatch.setattr(
            owner, operation, partial(getattr(owner, operation), verify_backup=verified)
        )
    yield owner
    end_restore_maintenance()


def migration_candidate(tmp_path):
    data, thumbs = tmp_path / "destination", tmp_path / "destination-thumbnails"
    data.mkdir()
    thumbs.mkdir()
    return {"provider": "local", "data_dir": str(data), "thumb_dir": str(thumbs)}


@pytest.fixture
def active_copy(db_session, tmp_path, migration_owner):
    from app.modules.storage.storage_backend.runtime import get_backend
    from tests.factories import build_model, build_stored_file

    source = get_backend()
    artifact = build_stored_file(
        db_session, source, build_model(db_session), data=b"retain"
    )
    plan = migration_owner.preflight(
        migration_candidate(tmp_path),
        backup_id="verified",
        policy={"retention_days": 0},
    )
    migration_owner.start(plan["id"], plan["plan_digest"])
    migration_owner.cutover(plan["id"])
    migration_owner.full_audit(plan["id"])
    return migration_owner, plan, source, artifact.path


class TestSourceConfig:
    def test_legacy_s3_environment_preserves_provider_identity(
        self, db_session, monkeypatch
    ):
        import json

        from app.modules.storage.vault_migration import _source_config

        monkeypatch.setitem(_overlay, "storage_backend", "s3")
        monkeypatch.setitem(_overlay, "s3_bucket", "fake-source-bucket")
        monkeypatch.setitem(_overlay, "s3_endpoint_url", "https://storage.example.test")
        monkeypatch.setitem(_overlay, "s3_region", "us-east-1")
        monkeypatch.setitem(_overlay, "s3_access_key", "fake-access")
        monkeypatch.setitem(_overlay, "s3_secret_key", "fake-secret")
        monkeypatch.setitem(_overlay, "s3_root", "owned-prefix")
        monkeypatch.setitem(_overlay, "storage_provider_config", "")

        config = json.loads(_source_config(db_session))

        assert config["provider"] == "s3"
        assert config["bucket"] == "fake-source-bucket"
        assert config["endpoint_url"] == "https://storage.example.test"
        assert config["root"] == "owned-prefix"
        assert config["access_key"] == "fake-access"
        assert config["secret_key"] == "fake-secret"

    def test_structured_environment_overrides_legacy_roots(
        self, db_session, tmp_path, monkeypatch
    ):
        import json

        from app.modules.storage.vault_migration import _source_config

        monkeypatch.setitem(
            _overlay,
            "storage_provider_config",
            json.dumps(
                {
                    "provider": "local",
                    "data_dir": str(tmp_path / "configured-data"),
                    "thumb_dir": str(tmp_path / "configured-thumbs"),
                }
            ),
        )

        config = json.loads(_source_config(db_session))

        assert config["data_dir"] == str(tmp_path / "configured-data")
        assert config["thumb_dir"] == str(tmp_path / "configured-thumbs")

    def test_unavailable_source_configuration_is_not_guessed(
        self, db_session, monkeypatch
    ):
        from app.modules.storage.vault_migration import _source_config

        monkeypatch.setitem(_overlay, "storage_backend", "unknown")
        monkeypatch.setitem(_overlay, "storage_provider_config", "")

        with pytest.raises(
            ValueError, match="migration_source_configuration_unavailable"
        ):
            _source_config(db_session)


class TestLocalStorageBackend:
    def test_local_backend_retains_its_roots_when_configuration_changes(
        self, tmp_path: Path
    ):
        source = tmp_path / "source"
        thumbs = tmp_path / "thumbs"
        _overlay.update(data_dir=source, thumb_dir=thumbs)
        backend = LocalStorageBackend()
        _overlay.update(
            data_dir=tmp_path / "destination", thumb_dir=tmp_path / "new-thumbs"
        )
        assert backend.blob_key("model", 1, "part.stl") == str(
            source / "model/v1/part.stl"
        )
        assert backend.thumbnail_key(1) == str(thumbs / "1.webp")
        assert backend.namespace_for(str(source / "part.stl")) == f"data:{source}"


class TestBuildConfiguredBackend:
    @pytest.mark.parametrize("provider", ["synology_webdav", "hetzner_storage_box"])
    def test_remote_candidate_does_not_rebind_active_storage(
        self, db_session, provider
    ):
        from app.modules.storage.storage_backend.factory import build_configured_backend
        from app.modules.storage.storage_backend.runtime import get_backend
        from app.modules.storage.storage_opendal import OpenDALStorageBackend
        from app.modules.storage.storage_providers import (
            parse_provider_config,
            resolve_transport,
        )
        from tests.fixtures.storage_presets import preset_configuration

        source = get_backend()
        before = dict(_overlay)
        config = parse_provider_config(preset_configuration(provider, root="candidate"))
        candidate = build_configured_backend(config)

        assert isinstance(candidate, OpenDALStorageBackend)
        assert candidate.backend_name == provider
        key = candidate.blob_key("part", 1, "part.stl")
        assert candidate.namespace_for(key) == resolve_transport(config).namespace
        assert key.endswith("/files/part/v1/part.stl")
        assert get_backend() is source
        assert _overlay == before

    def test_candidate_local_backend_never_changes_active_settings(
        self, tmp_path: Path
    ):
        from app.modules.storage.storage_backend.factory import build_configured_backend
        from app.modules.storage.storage_providers import parse_provider_config

        _overlay.update(
            data_dir=tmp_path / "active", thumb_dir=tmp_path / "active-thumbs"
        )
        candidate = build_configured_backend(
            parse_provider_config(
                {
                    "provider": "local",
                    "data_dir": str(tmp_path / "candidate"),
                    "thumb_dir": str(tmp_path / "candidate-thumbs"),
                }
            )
        )
        assert candidate.blob_key("model", 1, "part.stl") == str(
            tmp_path / "candidate/model/v1/part.stl"
        )
        assert _overlay["data_dir"] == tmp_path / "active"
        assert _overlay["thumb_dir"] == tmp_path / "active-thumbs"


class TestReadGeneration:
    def test_reader_keeps_source_adapter_after_activation(self, tmp_path: Path):
        from app.modules.storage.storage_backend import generations
        from app.modules.storage.storage_backend.runtime import (
            bind_backend,
            get_backend,
        )

        source = LocalStorageBackend(
            data_dir=tmp_path / "source", thumb_dir=tmp_path / "thumbs"
        )
        destination = LocalStorageBackend(
            data_dir=tmp_path / "destination", thumb_dir=tmp_path / "new-thumbs"
        )
        bind_backend(source)
        pinned = generations.pin()
        with generations.use(pinned):
            assert get_backend() is source
            pinned.planned()
            with generations.activation():
                generations.publish(destination, "migration-1")
            assert get_backend() is source
        assert get_backend() is destination
        assert generations.current_epoch() == "migration-1"

    def test_activation_cannot_mix_an_unplanned_reader(self, tmp_path: Path):
        import pytest

        from app.modules.storage.storage_backend import generations
        from app.modules.storage.storage_backend.runtime import (
            bind_backend,
            get_backend,
        )

        source = LocalStorageBackend(
            data_dir=tmp_path / "source", thumb_dir=tmp_path / "thumbs"
        )
        bind_backend(source)
        pinned = generations.pin()
        try:
            with pytest.raises(TimeoutError, match="reader_drain"):
                with generations.activation(timeout=0):
                    raise AssertionError("must not enter activation")
            assert get_backend() is source
        finally:
            pinned.close()


class TestRetainStorageObjects:
    def test_retention_exemption_is_exactly_one_candidate(self, tmp_path: Path):
        import pytest

        from app.core.errors import OperationError
        from app.runtime.maintenance import (
            allow_retained_destination_destruction,
            guarded_storage_destruction,
            retain_storage_objects,
        )

        class Endpoint:
            @guarded_storage_destruction
            def remove(self):
                return "removed"

        source, candidate, foreign = Endpoint(), Endpoint(), Endpoint()
        with retain_storage_objects():
            with allow_retained_destination_destruction(
                source=source, destination=candidate
            ):
                assert candidate.remove() == "removed"
                for protected in (source, foreign):
                    with pytest.raises(
                        OperationError, match="storage_snapshot_retained"
                    ):
                        protected.remove()
            with pytest.raises(OperationError, match="storage_snapshot_retained"):
                candidate.remove()


class TestVaultMigrations:
    def test_provider_corruption_is_recreated_only_from_its_receipt(
        self, db_session, tmp_path, migration_owner, monkeypatch
    ):
        from io import BytesIO

        from sqlmodel import select

        from app.db.models import VaultMigrationObject
        from app.modules.storage.storage_backend.runtime import get_backend
        from tests.factories import build_model, build_stored_file

        source = get_backend()
        artifact = build_stored_file(
            db_session, source, build_model(db_session), data=b"original"
        )
        plan = migration_owner.preflight(
            migration_candidate(tmp_path), backup_id="verified"
        )
        migration_owner.start(plan["id"], plan["plan_digest"])

        create_stream = LocalStorageBackend.create_stream

        def corrupt_write(backend, _stream, key):
            return create_stream(backend, BytesIO(b"corrupt!"), key)

        with monkeypatch.context() as fault:
            fault.setattr(LocalStorageBackend, "create_stream", corrupt_write)
            with pytest.raises(
                ValueError, match="migration_destination_verification_failed"
            ):
                migration_owner.advance(plan["id"])
        assert migration_owner.get(plan["id"])["failed_objects"] == 1
        migration_owner.resume(plan["id"], failed_only=True)

        result = migration_owner.advance(plan["id"])

        assert result["state"] == "ready"
        db_session.expire_all()
        obj = db_session.exec(
            select(VaultMigrationObject).where(
                VaultMigrationObject.run_id == plan["id"]
            )
        ).one()
        assert obj.attempts == 2
        assert Path(obj.destination_key).read_bytes() == b"original"
        assert source.read_bytes(artifact.path) == b"original"

    def test_unhealthy_committed_destination_keeps_recovery_gate(
        self, db_session, tmp_path, migration_owner, monkeypatch
    ):
        from app.db.models import VaultGeneration
        from app.modules.storage.storage_backend.runtime import get_backend
        from app.runtime.maintenance import restore_in_progress

        source = get_backend()
        plan = migration_owner.preflight(
            migration_candidate(tmp_path), backup_id="verified"
        )
        migration_owner.start(plan["id"], plan["plan_digest"])
        probe = LocalStorageBackend.health_probe

        def unavailable_destination(backend):
            return (
                probe(backend) if backend.data_dir == source.data_dir else {"ok": False}
            )

        with monkeypatch.context() as fault:
            fault.setattr(LocalStorageBackend, "health_probe", unavailable_destination)
            with pytest.raises(
                ValueError, match="migration_activated_destination_unhealthy"
            ):
                migration_owner.cutover(plan["id"])

        assert restore_in_progress()
        assert migration_owner.get(plan["id"])["state"] == "recovery_required"
        assert db_session.get(VaultGeneration, 1).activation_run_id == plan["id"]
        assert get_backend().data_dir != source.data_dir
        assert migration_owner.recover(plan["id"])["state"] == "active"
        assert not restore_in_progress()

    def test_preflight_is_unavailable_during_recovery(self, tmp_path, migration_owner):
        from app.runtime.maintenance import hold_restore_maintenance

        candidate = migration_candidate(tmp_path)
        hold_restore_maintenance()

        with pytest.raises(ValueError, match="migration_recovery_required"):
            migration_owner.preflight(candidate, backup_id="verified")

        assert list(Path(candidate["data_dir"]).iterdir()) == []
        assert migration_owner.list() == []

    def test_resume_cannot_bypass_recovery(self, tmp_path, migration_owner):
        from app.runtime.maintenance import hold_restore_maintenance

        plan = migration_owner.preflight(
            migration_candidate(tmp_path), backup_id="verified"
        )
        migration_owner.start(plan["id"], plan["plan_digest"])
        migration_owner.pause(plan["id"])
        hold_restore_maintenance()

        with pytest.raises(ValueError, match="migration_recovery_required"):
            migration_owner.resume(plan["id"])

        assert migration_owner.get(plan["id"])["state"] == "paused"

    def test_resume_rejects_a_changed_source_epoch(self, tmp_path, migration_owner):
        from app.modules.storage.storage_backend import generations
        from app.modules.storage.storage_backend.runtime import get_backend

        plan = migration_owner.preflight(
            migration_candidate(tmp_path), backup_id="verified"
        )
        migration_owner.start(plan["id"], plan["plan_digest"])
        migration_owner.pause(plan["id"])
        with generations.activation():
            generations.publish(get_backend(), "other-source-epoch")

        with pytest.raises(ValueError, match="migration_source_generation_changed"):
            migration_owner.resume(plan["id"])

        assert migration_owner.get(plan["id"])["state"] == "paused"

    def test_source_cleanup_respects_retention_period(
        self, db_session, tmp_path, migration_owner
    ):
        from app.modules.storage.storage_backend.runtime import get_backend
        from tests.factories import build_model, build_stored_file

        source = get_backend()
        artifact = build_stored_file(
            db_session, source, build_model(db_session), data=b"retained"
        )
        key = artifact.path
        plan = migration_owner.preflight(
            migration_candidate(tmp_path), backup_id="verified"
        )
        migration_owner.start(plan["id"], plan["plan_digest"])
        migration_owner.cutover(plan["id"])

        with pytest.raises(ValueError, match="migration_source_grace_required"):
            migration_owner.cleanup(plan["id"], confirmation=plan["id"], source=True)

        assert source.read_bytes(key) == b"retained"

    @pytest.mark.parametrize(
        ("action", "code"),
        [
            ("pause", "migration_cannot_pause"),
            ("resume", "migration_cannot_resume"),
            ("advance", "migration_not_copying"),
            ("cutover", "migration_not_ready"),
            ("full_audit", "migration_destination_not_active"),
            ("retain", "migration_destination_not_active"),
        ],
    )
    def test_unstarted_plan_rejects_invalid_actions(
        self, tmp_path, migration_owner, action, code
    ):
        plan = migration_owner.preflight(
            migration_candidate(tmp_path), backup_id="verified"
        )

        with pytest.raises(ValueError, match=code):
            getattr(migration_owner, action)(plan["id"])

        assert migration_owner.get(plan["id"])["state"] == "planned"

    def test_history_returns_newest_persisted_plan(self, tmp_path, migration_owner):
        plan = migration_owner.preflight(
            migration_candidate(tmp_path), backup_id="verified"
        )

        assert [run["id"] for run in migration_owner.list()] == [plan["id"]]
        with pytest.raises(ValueError, match="migration_not_found"):
            migration_owner.get("unknown")

    def test_missing_destination_root_is_not_created(self, tmp_path, migration_owner):
        candidate = migration_candidate(tmp_path)
        Path(candidate["data_dir"]).rmdir()

        with pytest.raises(ValueError, match="migration_destination_root_unavailable"):
            migration_owner.preflight(candidate, backup_id="verified")

        assert not Path(candidate["data_dir"]).exists()
        assert migration_owner.list() == []

    def test_foreign_binding_is_not_replaced(self, tmp_path, migration_owner):
        import json

        candidate = migration_candidate(tmp_path)
        marker = Path(candidate["data_dir"]) / ".printstash-storage-root.json"
        content = json.dumps({"format": 1, "role": "data", "installation": "other"})
        marker.write_text(content)

        with pytest.raises(ValueError, match="migration_destination_binding_invalid"):
            migration_owner.preflight(candidate, backup_id="verified")

        assert marker.read_text() == content
        assert migration_owner.list() == []

    def test_unhealthy_source_cannot_enroll_candidate(
        self, tmp_path, migration_owner, monkeypatch
    ):
        from app.modules.storage.storage_backend.runtime import get_backend

        candidate = migration_candidate(tmp_path)
        monkeypatch.setattr(get_backend(), "health_probe", lambda: {"ok": False})

        with pytest.raises(ValueError, match="migration_source_unhealthy"):
            migration_owner.preflight(candidate, backup_id="verified")

        assert list(Path(candidate["data_dir"]).iterdir()) == []

    def test_capacity_rejection_discards_unstarted_claim(
        self, tmp_path, migration_owner, monkeypatch
    ):
        from app.core.errors import ErrorKind, OperationError

        def denied(*args, **kwargs):
            raise OperationError("capacity_unavailable", kind=ErrorKind.BUSY)

        monkeypatch.setattr(migration_owner.capacity, "reserve", denied)

        with pytest.raises(OperationError, match="capacity_unavailable"):
            migration_owner.preflight(
                migration_candidate(tmp_path), backup_id="verified"
            )

        run = migration_owner.list()[0]
        assert run["state"] == "discarded"
        assert run["error_code"] == "migration_capacity_unavailable"

    def test_expired_preflight_cannot_start(
        self, db_session, tmp_path, migration_owner
    ):
        from datetime import timedelta

        from app.core.time import utcnow
        from app.db.models import VaultMigrationRun

        plan = migration_owner.preflight(
            migration_candidate(tmp_path), backup_id="verified"
        )
        run = db_session.get(VaultMigrationRun, plan["id"])
        run.expires_at = utcnow() - timedelta(seconds=1)
        db_session.add(run)
        db_session.commit()

        with pytest.raises(ValueError, match="migration_plan_stale"):
            migration_owner.start(plan["id"], plan["plan_digest"])

        assert migration_owner.get(plan["id"])["state"] == "planned"

    def test_changed_source_epoch_invalidates_preflight(
        self, tmp_path, migration_owner
    ):
        from app.modules.storage.storage_backend import generations
        from app.modules.storage.storage_backend.runtime import get_backend

        plan = migration_owner.preflight(
            migration_candidate(tmp_path), backup_id="verified"
        )
        with generations.activation():
            generations.publish(get_backend(), "newer-epoch")

        with pytest.raises(ValueError, match="migration_source_generation_changed"):
            migration_owner.start(plan["id"], plan["plan_digest"])

        assert migration_owner.get(plan["id"])["state"] == "planned"

    def test_parallel_batch_verifies_both_objects(
        self, migration_disk_db, db_session, tmp_path, migration_owner
    ):
        from app.modules.storage.storage_backend.runtime import get_backend
        from tests.factories import build_model, build_stored_file

        source = get_backend()
        first = build_stored_file(
            db_session, source, build_model(db_session), data=b"one"
        )
        second = build_stored_file(
            db_session, source, build_model(db_session), data=b"two"
        )
        plan = migration_owner.preflight(
            migration_candidate(tmp_path),
            backup_id="verified",
            policy={"concurrency": 2, "bandwidth_bytes_per_second": 1024},
        )
        migration_owner.start(plan["id"], plan["plan_digest"])

        result = migration_owner.advance(plan["id"])

        assert result["state"] == "ready"
        assert result["verified_objects"] == 2
        assert result["verified_bytes"] == 6
        assert source.read_bytes(first.path) == b"one"
        assert source.read_bytes(second.path) == b"two"

    def test_copy_receipt_journal_recovers_before_database_receipt(
        self, db_session, tmp_path, migration_owner, monkeypatch
    ):
        from app.modules.storage import migration_journal
        from app.modules.storage.storage_backend.runtime import get_backend
        from tests.factories import build_model, build_stored_file

        class Crash(BaseException):
            pass

        artifact = build_stored_file(
            db_session, get_backend(), build_model(db_session), data=b"durable"
        )
        original_key = artifact.path
        plan = migration_owner.preflight(
            migration_candidate(tmp_path), backup_id="verified"
        )
        migration_owner.start(plan["id"], plan["plan_digest"])
        append = migration_journal.append

        def crash(event):
            append(event)
            if event["phase"] == "copy_receipt":
                raise Crash()

        with monkeypatch.context() as fault:
            fault.setattr(migration_journal, "append", crash)
            with pytest.raises(Crash):
                migration_owner.advance(plan["id"])
        assert inspect_migration_recovery()
        assert migration_owner.recover(plan["id"])["state"] == "paused"
        migration_owner.resume(plan["id"])

        result = migration_owner.advance(plan["id"])

        assert result["state"] == "ready"
        assert result["skipped_objects"] == 1
        assert get_backend().read_bytes(original_key) == b"durable"

    def test_recovery_without_journal_holds_maintenance(
        self, tmp_path, migration_owner
    ):
        from app.runtime.maintenance import restore_in_progress

        plan = migration_owner.preflight(
            migration_candidate(tmp_path), backup_id="verified"
        )

        with pytest.raises(ValueError, match="migration_recovery_ambiguous"):
            migration_owner.recover(plan["id"])

        assert restore_in_progress()
        assert migration_owner.get(plan["id"])["state"] == "planned"

    @pytest.mark.parametrize("held", [False, True])
    def test_recovery_of_a_missing_run_leaves_maintenance_as_found(
        self, migration_owner, held
    ):
        from app.runtime.maintenance import (
            hold_restore_maintenance,
            restore_in_progress,
        )

        if held:
            hold_restore_maintenance()

        with pytest.raises(ValueError, match="migration_not_found"):
            migration_owner.recover("missing")

        assert restore_in_progress() is held

    @pytest.mark.parametrize("held", [False, True])
    def test_recovery_with_busy_readers_leaves_maintenance_as_found(
        self, tmp_path, migration_owner, monkeypatch, held
    ):
        from app.modules.storage.storage_backend import generations
        from app.runtime.maintenance import (
            hold_restore_maintenance,
            restore_in_progress,
        )

        plan = migration_owner.preflight(
            migration_candidate(tmp_path), backup_id="verified"
        )
        if held:
            hold_restore_maintenance()
        monkeypatch.setattr(
            generations, "activation", partial(generations.activation, timeout=0)
        )

        with generations.use(generations.pin()), pytest.raises(TimeoutError):
            migration_owner.recover(plan["id"])

        assert restore_in_progress() is held

    def test_recovery_nonce_mismatch_holds_maintenance(self, tmp_path, migration_owner):
        from app.modules.storage import migration_journal
        from app.runtime.maintenance import restore_in_progress

        plan = migration_owner.preflight(
            migration_candidate(tmp_path), backup_id="verified"
        )
        migration_owner.start(plan["id"], plan["plan_digest"])
        migration_journal.append(
            {"phase": "paused", "run_id": plan["id"], "nonce": "other-run"}
        )

        with pytest.raises(ValueError, match="migration_recovery_ambiguous"):
            migration_owner.recover(plan["id"])

        assert restore_in_progress()
        assert migration_owner.get(plan["id"])["state"] == "copying"

    def test_destination_recovery_refuses_changed_activation_snapshot(
        self, db_session, active_copy
    ):
        from sqlmodel import select

        from app.db.models import VaultMigrationObject
        from app.runtime.maintenance import restore_in_progress

        owner, plan, source, old_key = active_copy
        obj = db_session.exec(
            select(VaultMigrationObject).where(
                VaultMigrationObject.run_id == plan["id"]
            )
        ).one()
        Path(obj.destination_key).write_bytes(b"changed destination")

        with pytest.raises(ValueError, match="migration_recovery_destination_changed"):
            owner.recover(plan["id"])

        assert restore_in_progress()
        assert source.read_bytes(old_key) == b"retain"

    @pytest.mark.parametrize(
        "failure,code",
        [
            pytest.param(
                FileNotFoundError("fake-private-location"),
                "migration_source_missing",
                id="missing",
            ),
            pytest.param(
                OSError("fake-secret-provider-message"),
                "migration_storage_unavailable",
                id="provider-error",
            ),
        ],
    )
    def test_source_copy_failure_is_retryable_without_leaking_provider_error(
        self, db_session, tmp_path, migration_owner, monkeypatch, failure, code
    ):
        from app.modules.storage.storage_backend.runtime import get_backend
        from tests.factories import build_model, build_stored_file

        source = get_backend()
        artifact = build_stored_file(
            db_session, source, build_model(db_session), data=b"source"
        )
        plan = migration_owner.preflight(
            migration_candidate(tmp_path), backup_id="verified"
        )
        migration_owner.start(plan["id"], plan["plan_digest"])

        def unavailable(*_args, **_kwargs):
            raise failure

        with monkeypatch.context() as fault:
            fault.setattr(LocalStorageBackend, "stream_chunks", unavailable)
            with pytest.raises(type(failure), match="fake-"):
                migration_owner.advance(plan["id"])

        result = migration_owner.get(plan["id"])
        assert result["state"] == "paused"
        assert result["error_code"] == code
        assert result["retryable"] is True
        assert "fake-" not in str(result)
        assert get_backend() is source
        assert source.read_bytes(artifact.path) == b"source"

    def test_retry_failed_preserves_verified_objects(
        self, db_session, tmp_path, migration_owner, monkeypatch
    ):
        from sqlmodel import select

        from app.db.models import VaultMigrationObject
        from app.modules.storage.storage_backend.runtime import get_backend
        from tests.factories import build_model, build_stored_file

        source = get_backend()
        build_stored_file(db_session, source, build_model(db_session), data=b"one")
        build_stored_file(db_session, source, build_model(db_session), data=b"two")
        plan = migration_owner.preflight(
            migration_candidate(tmp_path), backup_id="verified"
        )
        migration_owner.start(plan["id"], plan["plan_digest"])
        migration_owner.advance(plan["id"], batch_size=1)

        def unavailable(*_args, **_kwargs):
            raise OSError("fake storage timeout")

        with monkeypatch.context() as fault:
            fault.setattr(LocalStorageBackend, "create_stream", unavailable)
            with pytest.raises(OSError, match="fake storage timeout"):
                migration_owner.advance(plan["id"])

        migration_owner.resume(plan["id"], failed_only=True)
        result = migration_owner.advance(plan["id"])

        assert result["state"] == "ready"
        assert result["verified_objects"] == 2
        db_session.expire_all()
        objects = db_session.exec(
            select(VaultMigrationObject).where(
                VaultMigrationObject.run_id == plan["id"]
            )
        ).all()
        assert sorted(obj.attempts for obj in objects) == [1, 2]

    def test_cleanup_requires_exact_confirmation(self, active_copy):
        owner, plan, source, key = active_copy

        with pytest.raises(ValueError, match="migration_cleanup_confirmation_required"):
            owner.cleanup(plan["id"], confirmation="other-run", source=True)

        assert source.read_bytes(key) == b"retain"

    def test_source_cleanup_requires_full_audit(
        self, db_session, tmp_path, migration_owner
    ):
        from app.modules.storage.storage_backend.runtime import get_backend
        from tests.factories import build_model, build_stored_file

        source = get_backend()
        artifact = build_stored_file(
            db_session, source, build_model(db_session), data=b"source"
        )
        key = artifact.path
        plan = migration_owner.preflight(
            migration_candidate(tmp_path),
            backup_id="verified",
            policy={"retention_days": 0},
        )
        migration_owner.start(plan["id"], plan["plan_digest"])
        migration_owner.cutover(plan["id"])

        with pytest.raises(ValueError, match="migration_full_audit_required"):
            migration_owner.cleanup(plan["id"], confirmation=plan["id"], source=True)

        assert source.read_bytes(key) == b"source"

    def test_active_destination_cannot_be_discarded(self, active_copy):
        owner, plan, source, key = active_copy

        with pytest.raises(ValueError, match="migration_destination_discard_forbidden"):
            owner.cleanup(plan["id"], confirmation=plan["id"], source=False)

        assert owner.get(plan["id"])["state"] == "active"
        assert source.read_bytes(key) == b"retain"

    def test_baseline_copies_trash_without_deleting_source(
        self, db_session, tmp_path, migration_owner
    ):
        from app.core.errors import OperationError
        from app.core.time import utcnow
        from app.modules.storage.storage_backend.runtime import get_backend
        from app.modules.storage.storage_ownership import matching_creation_receipt
        from tests.factories import build_model, build_stored_file

        source = get_backend()
        model = build_model(db_session, deleted_at=utcnow())
        artifact = build_stored_file(
            db_session, source, model, data=b"original bytes", deleted_at=utcnow()
        )
        old_key = artifact.path
        receipt = matching_creation_receipt(db_session, source, old_key)
        assert receipt is not None
        result = migration_owner.preflight(
            migration_candidate(tmp_path), backup_id="verified-backup"
        )
        migration_owner.start(result["id"], result["plan_digest"])
        with pytest.raises(OperationError, match="storage_snapshot_retained"):
            source.rollback_create(receipt)
        result = migration_owner.advance(result["id"])
        assert result["state"] == "ready"
        assert result["verified_objects"] == 1
        assert source.read_bytes(old_key) == b"original bytes"
        assert get_backend() is source
        assert db_session.get(type(artifact), artifact.id).path == old_key

    def test_destination_collision_keeps_foreign_bytes(
        self, db_session, tmp_path, migration_owner
    ):
        candidate = migration_candidate(tmp_path)
        foreign = Path(candidate["data_dir"]) / "foreign.stl"
        foreign.write_bytes(b"not owned")
        with pytest.raises(ValueError, match="destination_not_empty"):
            migration_owner.preflight(candidate, backup_id="verified-backup")
        assert foreign.read_bytes() == b"not owned"

    def test_stale_plan_cannot_start(self, db_session, tmp_path, migration_owner):
        result = migration_owner.preflight(
            migration_candidate(tmp_path), backup_id="verified-backup"
        )
        with pytest.raises(ValueError, match="plan_stale"):
            migration_owner.start(result["id"], "different-plan")
        assert migration_owner.get(result["id"])["state"] == "planned"

    def test_source_audit_refuses_missing_primary(
        self, db_session, tmp_path, migration_owner
    ):
        from tests.factories import build_file, build_model

        build_file(
            db_session, build_model(db_session), path=str(tmp_path / "missing.stl")
        )
        with pytest.raises(ValueError, match="migration_audit_failed"):
            migration_owner.preflight(
                migration_candidate(tmp_path), backup_id="verified-backup"
            )

    def test_cutover_includes_baseline_ingestion_delta(
        self, db_session, tmp_path, migration_owner
    ):
        from app.db.models import File, VaultGeneration
        from app.modules.storage.storage_backend.runtime import get_backend
        from tests.factories import build_model, build_stored_file

        source = get_backend()
        baseline = build_stored_file(
            db_session, source, build_model(db_session), data=b"baseline"
        )
        baseline_id, old_key = baseline.id, baseline.path
        plan = migration_owner.preflight(
            migration_candidate(tmp_path), backup_id="verified-backup"
        )
        migration_owner.start(plan["id"], plan["plan_digest"])
        migration_owner.advance(plan["id"])
        delta = build_stored_file(
            db_session, source, build_model(db_session), data=b"delta"
        )
        delta_id, delta_key = delta.id, delta.path
        result = migration_owner.cutover(plan["id"])
        assert result["state"] == "active"
        assert result["delta_objects"] == 1
        assert result["verified_objects"] == 2
        assert result["post_audit"]["critical_count"] == 0
        db_session.expire_all()
        assert (
            get_backend().read_bytes(db_session.get(File, baseline_id).path)
            == b"baseline"
        )
        assert get_backend().read_bytes(db_session.get(File, delta_id).path) == b"delta"
        assert source.read_bytes(old_key) == b"baseline"
        assert source.read_bytes(delta_key) == b"delta"
        assert db_session.get(VaultGeneration, 1).activation_run_id == plan["id"]

    def test_baseline_blocks_logical_purge_before_claiming_rows(
        self, db_session, tmp_path, migration_owner
    ):
        from app.core.errors import OperationError
        from app.db.models import Model
        from app.modules.library.trash import hard_delete_model, soft_delete_model
        from app.modules.storage.storage_backend.runtime import get_backend
        from tests.factories import build_model, build_stored_file

        model = build_model(db_session)
        artifact = build_stored_file(db_session, get_backend(), model, data=b"retained")
        model_id, key = model.id, artifact.path
        plan = migration_owner.preflight(
            migration_candidate(tmp_path), backup_id="verified"
        )
        migration_owner.start(plan["id"], plan["plan_digest"])
        soft_delete_model(db_session, model)
        db_session.commit()
        with pytest.raises(OperationError, match="storage_snapshot_retained"):
            hard_delete_model(db_session, model)
        db_session.expire_all()
        retained = db_session.get(Model, model_id)
        assert retained.deleted_at is not None
        assert retained.purge_token is None
        assert get_backend().read_bytes(key) == b"retained"

    def test_baseline_blocks_provider_reconfiguration(
        self, db_session, tmp_path, migration_owner
    ):
        from app.core.errors import OperationError
        from app.modules.administration.runtime_config import update_storage_provider
        from app.modules.storage.storage_backend.runtime import get_backend

        source = get_backend()
        candidate = migration_candidate(tmp_path)
        plan = migration_owner.preflight(candidate, backup_id="verified")
        migration_owner.start(plan["id"], plan["plan_digest"])
        with pytest.raises(OperationError, match="storage_snapshot_retained"):
            update_storage_provider(db_session, provider="local", raw_config=candidate)
        assert get_backend() is source

    def test_baseline_blocks_restore_before_backup_lookup(
        self, db_session, tmp_path, migration_owner
    ):
        from app.core.errors import OperationError
        from app.modules.backups.backup.restore import restore_backup

        plan = migration_owner.preflight(
            migration_candidate(tmp_path), backup_id="verified"
        )
        migration_owner.start(plan["id"], plan["plan_digest"])
        with pytest.raises(OperationError, match="storage_snapshot_retained"):
            restore_backup("does-not-exist")

    @pytest.mark.parametrize(
        "phase", ["draining", "delta_copy", "verifying", "activating"]
    )
    def test_restart_before_activation_requires_explicit_resume(
        self, db_session, tmp_path, migration_owner, monkeypatch, phase
    ):
        from app.modules.storage.storage_backend.runtime import get_backend
        from tests.factories import build_model, build_stored_file

        class SimulatedCrash(BaseException):
            pass

        source = get_backend()
        artifact = build_stored_file(
            db_session, source, build_model(db_session), data=b"restart"
        )
        key = artifact.path
        plan = migration_owner.preflight(
            migration_candidate(tmp_path), backup_id="verified"
        )
        migration_owner.start(plan["id"], plan["plan_digest"])
        migration_owner.advance(plan["id"])
        original = migration_owner._phase

        def crash_after_phase(run_id, state, **kwargs):
            original(run_id, state, **kwargs)
            if state == phase:
                raise SimulatedCrash()

        with monkeypatch.context() as crash:
            crash.setattr(migration_owner, "_phase", crash_after_phase)
            with pytest.raises(SimulatedCrash):
                migration_owner.cutover(plan["id"])
        assert inspect_migration_recovery()
        result = migration_owner.recover(plan["id"])
        assert result["state"] == "paused"
        assert get_backend().read_bytes(key) == b"restart"
        migration_owner.resume(plan["id"])
        result = migration_owner.advance(plan["id"])
        assert result["skipped_objects"] == 1
        assert migration_owner.cutover(plan["id"])["state"] == "active"

    def test_restart_after_database_commit_keeps_destination_authoritative(
        self, db_session, tmp_path, migration_owner, monkeypatch
    ):
        from app.db.models import File
        from app.modules.storage import migration_journal
        from app.modules.storage.storage_backend.runtime import get_backend
        from tests.factories import build_model, build_stored_file

        class SimulatedCrash(BaseException):
            pass

        source = get_backend()
        artifact = build_stored_file(
            db_session, source, build_model(db_session), data=b"committed"
        )
        artifact_id, old_key = artifact.id, artifact.path
        plan = migration_owner.preflight(
            migration_candidate(tmp_path), backup_id="verified"
        )
        migration_owner.start(plan["id"], plan["plan_digest"])
        original = migration_journal.append

        def crash_after_commit(event):
            original(event)
            if event["phase"] == "database_active":
                raise SimulatedCrash()

        with monkeypatch.context() as crash:
            crash.setattr(migration_journal, "append", crash_after_commit)
            with pytest.raises(SimulatedCrash):
                migration_owner.cutover(plan["id"])
        assert inspect_migration_recovery()
        result = migration_owner.recover(plan["id"])
        assert result["state"] == "active"
        db_session.expire_all()
        new_key = db_session.get(File, artifact_id).path
        assert new_key != old_key
        assert get_backend().read_bytes(new_key) == b"committed"
        assert source.read_bytes(old_key) == b"committed"

    def test_destination_recovery_respects_post_activation_deletion(
        self, db_session, tmp_path, migration_owner
    ):
        from sqlmodel import select

        from app.db.models import Model, OwnedStorageObject, StorageDeleteIntent
        from app.modules.library.trash import hard_delete_model
        from app.modules.storage import vault_migration
        from app.modules.storage.storage_backend.runtime import get_backend
        from app.modules.storage.storage_deletion import process_storage_delete_intents
        from app.modules.storage.storage_ownership import provider_ref_for_backend
        from tests.factories import build_model, build_stored_file

        source = get_backend()
        model = build_model(db_session)
        artifact = build_stored_file(db_session, source, model, data=b"deleted later")
        model_id, source_key = model.id, artifact.path
        plan = migration_owner.preflight(
            migration_candidate(tmp_path), backup_id="verified"
        )
        migration_owner.start(plan["id"], plan["plan_digest"])
        migration_owner.cutover(plan["id"])
        destination = get_backend()
        vault_migration.record_first_destination_write()
        db_session.expire_all()
        destination_key = artifact.path
        ownership = db_session.exec(
            select(OwnedStorageObject).where(OwnedStorageObject.key == destination_key)
        ).one()
        destination_ref = provider_ref_for_backend(
            destination, namespace=ownership.namespace
        )
        assert ownership.provider_ref == destination_ref
        hard_delete_model(db_session, db_session.get(Model, model_id))
        db_session.commit()
        process_storage_delete_intents()
        assert not destination.exists(destination_key)
        deletion = db_session.exec(
            select(StorageDeleteIntent).where(
                StorageDeleteIntent.key == destination_key
            )
        ).one()
        assert deletion.status == "completed"
        assert deletion.provider_ref == destination_ref

        result = migration_owner.recover(plan["id"])

        assert result["state"] == "active"
        assert result["post_audit"]["state"] == "completed"
        assert result["post_audit"]["critical_count"] == 0
        assert get_backend().blob_key("probe", 1, "a.stl") == destination.blob_key(
            "probe", 1, "a.stl"
        )
        assert db_session.get(Model, model_id) is None
        assert source.read_bytes(source_key) == b"deleted later"
        assert not inspect_migration_recovery()

    def test_destination_recovery_refuses_corrupted_current_artifact(
        self, db_session, tmp_path, migration_owner
    ):
        from app.modules.storage import vault_migration
        from app.modules.storage.storage_backend.runtime import get_backend
        from app.runtime.maintenance import restore_in_progress
        from tests.factories import build_model, build_stored_file

        artifact = build_stored_file(
            db_session, get_backend(), build_model(db_session), data=b"current"
        )
        plan = migration_owner.preflight(
            migration_candidate(tmp_path), backup_id="verified"
        )
        migration_owner.start(plan["id"], plan["plan_digest"])
        migration_owner.cutover(plan["id"])
        vault_migration.record_first_destination_write()
        db_session.expire_all()
        Path(artifact.path).write_bytes(b"corrupt")

        with pytest.raises(ValueError, match="migration_recovery_destination_changed"):
            migration_owner.recover(plan["id"])

        assert restore_in_progress()
        assert get_backend().read_bytes(artifact.path) == b"corrupt"

    def test_drain_timeout_leaves_source_authoritative(
        self, db_session, tmp_path, migration_owner, monkeypatch
    ):
        from app.modules.storage.storage_backend.runtime import get_backend
        from app.runtime import maintenance
        from tests.factories import build_model, build_stored_file

        source = get_backend()
        artifact = build_stored_file(
            db_session, source, build_model(db_session), data=b"source"
        )
        original_key = artifact.path
        plan = migration_owner.preflight(
            migration_candidate(tmp_path), backup_id="verified"
        )
        migration_owner.start(plan["id"], plan["plan_digest"])
        monkeypatch.setattr(maintenance, "_RESTORE_DRAIN_TIMEOUT_S", 0)
        assert maintenance.begin_mutating_operation()
        try:
            with pytest.raises(maintenance.RestoreConflictError):
                migration_owner.cutover(plan["id"])
        finally:
            maintenance.end_mutating_operation()
        assert not maintenance.restore_in_progress()
        db_session.expire_all()
        assert artifact.path == original_key
        assert get_backend().read_bytes(original_key) == b"source"
        assert migration_owner.get(plan["id"])["state"] == "paused"

    def test_changed_destination_receipt_is_never_adopted_on_resume(
        self, db_session, tmp_path, migration_owner
    ):
        from sqlmodel import select

        from app.db.models import VaultMigrationObject
        from app.modules.storage.storage_backend.runtime import get_backend
        from tests.factories import build_model, build_stored_file

        source = get_backend()
        artifact = build_stored_file(
            db_session, source, build_model(db_session), data=b"original"
        )
        plan = migration_owner.preflight(
            migration_candidate(tmp_path), backup_id="verified"
        )
        migration_owner.start(plan["id"], plan["plan_digest"])
        migration_owner.advance(plan["id"])
        obj = db_session.exec(
            select(VaultMigrationObject).where(
                VaultMigrationObject.run_id == plan["id"]
            )
        ).one()
        destination = Path(obj.destination_key)
        destination.unlink()
        destination.write_bytes(b"foreign replacement")
        migration_owner.resume(plan["id"])
        with pytest.raises(ValueError, match="migration_destination_identity_changed"):
            migration_owner.advance(plan["id"])
        result = migration_owner.get(plan["id"])
        assert result["state"] == "paused"
        assert result["retryable"] is False
        assert source.read_bytes(artifact.path) == b"original"
        assert destination.read_bytes() == b"foreign replacement"

    def test_local_destination_cannot_overlap_source_roots(
        self, db_session, tmp_path, migration_owner
    ):
        from app.modules.storage.storage_backend.runtime import get_backend

        candidate = migration_candidate(tmp_path)
        candidate["data_dir"] = str(get_backend().data_dir / "nested")
        Path(candidate["data_dir"]).mkdir()
        with pytest.raises(ValueError, match="migration_destination_roots_overlap"):
            migration_owner.preflight(candidate, backup_id="verified")

    def test_incomplete_native_upload_is_fenced_to_retained_source(
        self, db_session, tmp_path, migration_owner
    ):
        import json

        from app.core.secrets import encrypt_secret
        from app.db.models import ArtifactUploadSession, ArtifactUploadState
        from app.modules.ingestion.artifact_uploads import (
            ArtifactUploadError,
            SqlArtifactUploadManager,
        )
        from app.modules.storage.migration_identity import namespace_ref
        from app.modules.storage.storage_backend.runtime import get_backend
        from tests.factories import build_artifact_upload, build_user

        source = get_backend()
        actor = build_user(db_session)
        upload = build_artifact_upload(
            db_session,
            actor,
            adapter_id="native_parts",
            state=ArtifactUploadState.UPLOADING,
            destination_ref=namespace_ref(source),
            protected_native_id=encrypt_secret(
                json.dumps(
                    {
                        "key": source.capture_upload_slot_key("native-incomplete"),
                        "upload_id": "retained-native-handle",
                        "ownership_token": "exact-owner",
                    }
                )
            ),
        )
        upload_id = upload.id
        plan = migration_owner.preflight(
            migration_candidate(tmp_path),
            backup_id="verified",
            policy={"retention_days": 0},
        )
        migration_owner.start(plan["id"], plan["plan_digest"])
        migration_owner.cutover(plan["id"])
        db_session.expire_all()
        fenced = db_session.get(ArtifactUploadSession, upload_id)
        assert fenced.state == "failed"
        assert fenced.error_code == "artifact_upload_vault_generation_changed"
        assert fenced.retryable is False
        manager = SqlArtifactUploadManager(db_session)
        with pytest.raises(ArtifactUploadError, match="state_conflict"):
            manager.finalize(upload_id, actor)
        assert namespace_ref(manager.adapter_for(fenced).backend) == namespace_ref(
            source
        )
        with pytest.raises(
            ValueError, match="migration_source_upload_cleanup_required"
        ):
            migration_owner.cleanup(plan["id"], confirmation=plan["id"], source=True)

    def test_completed_native_staging_relocates_encrypted_receipt(
        self, db_session, tmp_path, migration_owner
    ):
        import hashlib
        import json
        from dataclasses import asdict

        from app.core.secrets import encrypt_secret
        from app.db.models import ArtifactUploadSession, ArtifactUploadState
        from app.modules.ingestion.artifact_uploads import SqlArtifactUploadManager
        from app.modules.ingestion.artifact_uploads.native_parts import (
            NativeMultipartUploadAdapter,
        )
        from app.modules.storage.migration_identity import namespace_ref
        from app.modules.storage.storage_backend.runtime import get_backend
        from tests.factories import build_artifact_upload, build_user

        source = get_backend()
        actor = build_user(db_session)
        receipt = source.create_bytes(
            b"data", source.capture_upload_slot_key("native-completed")
        )
        protected = encrypt_secret(
            json.dumps(
                {
                    "key": receipt.key,
                    "upload_id": "completed-native-handle",
                    "ownership_token": "exact-owner",
                    "completion_receipt": asdict(receipt),
                }
            )
        )
        upload = build_artifact_upload(
            db_session,
            actor,
            adapter_id="native_parts",
            state=ArtifactUploadState.VERIFYING,
            destination_ref=namespace_ref(source),
            client_sha256=hashlib.sha256(b"data").hexdigest(),
            protected_native_id=protected,
            error_code="artifact_upload_verification_interrupted",
            retryable=True,
        )
        upload_id = upload.id
        plan = migration_owner.preflight(
            migration_candidate(tmp_path), backup_id="verified"
        )
        migration_owner.start(plan["id"], plan["plan_digest"])
        migration_owner.cutover(plan["id"])
        db_session.expire_all()
        relocated = db_session.get(ArtifactUploadSession, upload_id)
        assert relocated.destination_ref == namespace_ref(get_backend())
        moved = NativeMultipartUploadAdapter.completion_receipt(relocated)
        assert moved.key != receipt.key
        assert get_backend().creation_matches(moved)
        assert source.creation_matches(receipt)
        _, staged = SqlArtifactUploadManager(db_session).finalize(upload_id, actor)
        assert staged.materialize().read_bytes() == b"data"

    def test_api_chunk_session_can_finish_after_cutover(
        self, db_session, tmp_path, migration_owner
    ):
        import hashlib

        from app.modules.ingestion.artifact_uploads import (
            SqlArtifactUploadManager,
            UploadRequest,
        )
        from app.modules.ingestion.artifact_uploads.contracts import ChunkReceipt
        from tests.factories import build_user

        actor = build_user(db_session)
        upload = SqlArtifactUploadManager(db_session).create(
            UploadRequest(
                purpose="model",
                target_role="new_model",
                target_id=None,
                filename="part.stl",
                media_type="model/stl",
                size_bytes=4,
                client_sha256=None,
                options={},
            ),
            actor,
        )
        plan = migration_owner.preflight(
            migration_candidate(tmp_path), backup_id="verified"
        )
        migration_owner.start(plan["id"], plan["plan_digest"])
        migration_owner.cutover(plan["id"])
        manager = SqlArtifactUploadManager(db_session)
        manager.record_chunk(
            upload.id,
            ChunkReceipt(
                index=0,
                offset=0,
                size_bytes=4,
                sha256=hashlib.sha256(b"data").hexdigest(),
            ),
            b"data",
            actor,
        )
        _, staged = manager.finalize(upload.id, actor)
        assert staged.materialize().read_bytes() == b"data"

    def test_cleanup_preserves_changed_source_identity(self, active_copy):
        owner, plan, source, key = active_copy
        path = Path(key)
        path.unlink()
        path.write_bytes(b"foreign replacement")
        result = owner.cleanup(
            plan["id"], confirmation=plan["id"], source=True, backup_id="fresh"
        )
        assert result["state"] == "active"
        assert result["cleanup_findings"][0]["code"] == "identity_changed"
        assert source.read_bytes(key) == b"foreign replacement"

    @pytest.mark.parametrize("remove_credentials", [False, True])
    def test_explicit_retention_never_deletes_source(
        self, active_copy, db_session, remove_credentials
    ):
        from app.db.models import VaultMigrationRun

        owner, plan, source, key = active_copy
        result = owner.retain(plan["id"], remove_credentials=remove_credentials)
        assert result["state"] == "complete"
        assert result["cleanup_after"] is None
        assert result["cleanup_outcome"] == (
            "manual_cleanup" if remove_credentials else "retained_indefinitely"
        )
        assert source.read_bytes(key) == b"retain"
        db_session.expire_all()
        assert (
            db_session.get(VaultMigrationRun, plan["id"]).source_config == "{}"
        ) is remove_credentials

    def test_cleanup_waits_for_old_generation_stream(
        self, db_session, tmp_path, migration_owner
    ):
        from app.modules.storage.storage_backend import generations
        from app.modules.storage.storage_backend.runtime import get_backend
        from tests.factories import build_model, build_stored_file

        source = get_backend()
        artifact = build_stored_file(
            db_session, source, build_model(db_session), data=b"stream"
        )
        key = artifact.path
        plan = migration_owner.preflight(
            migration_candidate(tmp_path),
            backup_id="verified",
            policy={"retention_days": 0},
        )
        migration_owner.start(plan["id"], plan["plan_digest"])
        pinned = generations.pin()
        pinned.planned()
        try:
            migration_owner.cutover(plan["id"])
            migration_owner.full_audit(plan["id"])
            with pytest.raises(ValueError, match="migration_source_readers_busy"):
                migration_owner.cleanup(
                    plan["id"], confirmation=plan["id"], source=True, backup_id="fresh"
                )
            assert source.read_bytes(key) == b"stream"
        finally:
            pinned.close()
        assert (
            migration_owner.cleanup(
                plan["id"], confirmation=plan["id"], source=True, backup_id="fresh"
            )["state"]
            == "cleaned"
        )
        assert not source.exists(key)

    def test_second_preflight_cannot_create_an_overlapping_workflow(
        self, db_session, tmp_path, migration_owner
    ):
        migration_owner.preflight(migration_candidate(tmp_path), backup_id="verified")
        another = tmp_path / "another"
        another.mkdir()
        candidate = migration_candidate(another)
        with pytest.raises(ValueError, match="migration_already_running"):
            migration_owner.preflight(candidate, backup_id="verified")
        assert list(Path(candidate["data_dir"]).iterdir()) == []

    def test_discard_deletes_only_receipt_proven_destination_copy(
        self, db_session, tmp_path, migration_owner
    ):
        from sqlmodel import select

        from app.db.models import VaultMigrationObject
        from app.modules.storage.storage_backend.runtime import get_backend
        from tests.factories import build_model, build_stored_file

        source = get_backend()
        artifact = build_stored_file(
            db_session, source, build_model(db_session), data=b"original"
        )
        plan = migration_owner.preflight(
            migration_candidate(tmp_path), backup_id="verified"
        )
        migration_owner.start(plan["id"], plan["plan_digest"])
        migration_owner.advance(plan["id"])
        destination_key = (
            db_session.exec(
                select(VaultMigrationObject).where(
                    VaultMigrationObject.run_id == plan["id"]
                )
            )
            .one()
            .destination_key
        )
        result = migration_owner.cleanup(
            plan["id"], confirmation=plan["id"], source=False
        )
        assert result["state"] == "discarded"
        assert not Path(destination_key).exists()
        assert get_backend() is source
        assert source.read_bytes(artifact.path) == b"original"

    def test_uncertain_destination_copy_is_preserved_on_discard(
        self, db_session, tmp_path, migration_owner
    ):
        from sqlmodel import select

        from app.db.models import VaultMigrationObject
        from app.modules.storage.storage_backend.runtime import get_backend
        from tests.factories import build_model, build_stored_file

        source = get_backend()
        build_stored_file(db_session, source, build_model(db_session), data=b"original")
        plan = migration_owner.preflight(
            migration_candidate(tmp_path), backup_id="verified"
        )
        obj = db_session.exec(
            select(VaultMigrationObject).where(
                VaultMigrationObject.run_id == plan["id"]
            )
        ).one()
        destination = Path(obj.destination_key)
        destination.parent.mkdir(parents=True)
        destination.write_bytes(b"uncertain copy")
        result = migration_owner.cleanup(
            plan["id"], confirmation=plan["id"], source=False
        )
        assert result["state"] == "planned"
        assert result["cleanup_findings"] == [
            {"object_id": obj.id, "code": "ownership_unverified"}
        ]
        assert destination.read_bytes() == b"uncertain copy"

    def test_full_census_preserves_managed_objects_but_excludes_linked_files(
        self, db_session, tmp_path, migration_owner
    ):
        import hashlib
        import json

        from app.db.models import DocumentKind
        from app.modules.ingestion.staging_leases import create_capture_slot_lease
        from app.modules.storage.migration_census import census
        from app.modules.storage.storage_backend.factory import build_configured_backend
        from app.modules.storage.storage_backend.runtime import get_backend
        from app.modules.storage.storage_providers import parse_provider_config
        from tests.factories import (
            build_capture_slot,
            build_collection,
            build_document,
            build_file,
            build_inbox_item,
            build_model,
            build_stored_file,
            build_user,
            store_owned_bytes,
        )

        source = get_backend()
        model = build_model(db_session)
        primary = build_stored_file(db_session, source, model, data=b"primary")
        external_path = tmp_path / "linked.stl"
        external_path.write_bytes(b"external")
        external = build_file(
            db_session,
            model,
            path=str(external_path),
            external=True,
            size_bytes=8,
            sha256=hashlib.sha256(b"external").hexdigest(),
        )
        document = build_document(
            db_session,
            kind=DocumentKind.PDF,
            size_bytes=1,
            sha256=hashlib.sha256(b"x").hexdigest(),
        )
        document.body = (
            f"![embedded](/api/v1/documents/{document.id}/images/diagram.png)"
        )
        collection = build_collection(db_session)
        collection.readme = (
            f"![embedded](/api/v1/collections/{collection.id}/images/photo.png)"
        )
        cover_name = f"{'c' * 64}.png"
        collection.cover_selection = {"kind": "image", "filename": cover_name}
        owner = build_user(db_session)
        item = build_inbox_item(db_session, owner)
        slot = build_capture_slot(
            db_session, item, sha256=hashlib.sha256(b"x").hexdigest()
        )
        slot.storage_key = source.capture_upload_slot_key(slot.id)
        lease = create_capture_slot_lease(
            db_session,
            slot_id=slot.id,
            owner_user_id=owner.id,
            destination_key=slot.storage_key,
            size_bytes=1,
            sha256=slot.sha256,
        )
        managed = {
            primary.path,
            source.thumbnail_key(primary.id),
            source.thumbnail_key(external.id),
            source.stl_cache_key(primary.sha256),
            source.document_file_key(document.id, document.filename),
            source.document_image_key(document.id, "diagram.png"),
            source.collection_image_key(collection.id, "photo.png"),
            source.collection_image_key(collection.id, cover_name),
            slot.storage_key,
        }
        for key in managed - {primary.path}:
            store_owned_bytes(db_session, source, key, b"x")
        for row in (document, collection, slot, lease):
            db_session.add(row)
        db_session.commit()
        source_slot, lease_path = slot.storage_key, lease.path
        candidate_config = migration_candidate(tmp_path)
        candidate = build_configured_backend(parse_provider_config(candidate_config))
        blobs = census(db_session, source, candidate)
        assert {blob.source_key for blob in blobs} == managed
        assert str(external_path) not in {blob.source_key for blob in blobs}
        plan = migration_owner.preflight(candidate_config, backup_id="verified")
        migration_owner.start(plan["id"], plan["plan_digest"])
        migration_owner.cutover(plan["id"])
        destination = get_backend()
        for blob in blobs:
            assert destination.read_bytes(blob.destination_key) == source.read_bytes(
                blob.source_key
            )
        db_session.expire_all()
        assert external.path == str(external_path)
        assert external_path.read_bytes() == b"external"
        assert slot.storage_key != source_slot
        assert lease.destination_key == slot.storage_key
        assert lease.path == lease_path
        assert json.loads(lease.receipt_json)["key"] == slot.storage_key
        assert json.loads(slot.receipt_json)["key"] == slot.storage_key


class TestVaultGenerationMiddleware:
    @pytest.mark.asyncio
    async def test_http_stream_retains_coherent_source_generation(
        self, db_session, tmp_path
    ):
        import asyncio

        from app.api.vault_generation import VaultGenerationMiddleware
        from app.modules.storage.storage_backend import generations
        from app.modules.storage.storage_backend.runtime import (
            bind_backend,
            get_backend,
        )

        source = get_backend()
        old_key = source.blob_key("reader", 1, "part.stl")
        source.create_bytes(b"old generation", old_key)
        candidate = LocalStorageBackend(
            data_dir=tmp_path / "candidate", thumb_dir=tmp_path / "thumbs"
        )
        headers = asyncio.Event()
        continue_stream = asyncio.Event()
        body = []

        async def application(scope, receive, send):
            catalog_key = old_key
            await send({"type": "http.response.start", "status": 200, "headers": []})
            await continue_stream.wait()
            await send(
                {
                    "type": "http.response.body",
                    "body": get_backend().read_bytes(catalog_key),
                }
            )

        async def receive():
            return {"type": "http.request", "body": b""}

        async def send(message):
            if message["type"] == "http.response.start":
                headers.set()
            elif message["type"] == "http.response.body":
                body.append(message["body"])

        task = asyncio.create_task(
            VaultGenerationMiddleware(application)(
                {"type": "http", "path": "/api/v1/files/1/download", "method": "GET"},
                receive,
                send,
            )
        )
        await asyncio.wait_for(headers.wait(), 2)
        with generations.activation():
            generations.publish(candidate, "http-next")
        continue_stream.set()
        await asyncio.wait_for(task, 2)
        assert body == [b"old generation"]
        assert get_backend() is candidate
        bind_backend(source)

    @pytest.mark.asyncio
    async def test_cutover_drains_background_work_after_response_headers(
        self, db_session
    ):
        import asyncio
        import threading

        from app.api.vault_generation import VaultGenerationMiddleware
        from app.runtime.maintenance import (
            begin_restore_maintenance,
            end_restore_maintenance,
            restore_in_progress,
        )

        assert not restore_in_progress()
        headers, complete_background = asyncio.Event(), asyncio.Event()
        entered = threading.Event()

        async def application(scope, receive, send):
            await send({"type": "http.response.start", "status": 200, "headers": []})
            await send({"type": "http.response.body", "body": b"ok"})
            await complete_background.wait()

        async def receive():
            return {"type": "http.request", "body": b""}

        async def send(message):
            if message["type"] == "http.response.start":
                headers.set()

        request = asyncio.create_task(
            VaultGenerationMiddleware(application)(
                {
                    "type": "http",
                    "path": "/api/v1/maintenance/audits",
                    "method": "POST",
                },
                receive,
                send,
            )
        )
        await asyncio.wait_for(headers.wait(), 2)

        def cutover():
            begin_restore_maintenance()
            entered.set()

        drain = threading.Thread(target=cutover)
        drain.start()
        async with asyncio.timeout(2):
            while not restore_in_progress():
                await asyncio.sleep(0)
        assert not entered.is_set()
        complete_background.set()
        try:
            await asyncio.wait_for(request, 2)
            drain.join(timeout=2)
            assert entered.is_set()
        finally:
            end_restore_maintenance()
            drain.join(timeout=2)
            assert not drain.is_alive()


class TestDurableRetention:
    def test_migration_protects_source_without_process_memory(
        self, migration_owner, tmp_path
    ):
        from app.runtime import maintenance

        plan = migration_owner.preflight(
            migration_candidate(tmp_path), backup_id="verified"
        )
        migration_owner.start(plan["id"], plan["plan_digest"])
        maintenance.reset_for_tests()
        with pytest.raises(
            maintenance.OperationError, match="storage_snapshot_retained"
        ):
            with maintenance.destructive_operation():
                pytest.fail(
                    "lost migration retention when process memory was discarded"
                )
