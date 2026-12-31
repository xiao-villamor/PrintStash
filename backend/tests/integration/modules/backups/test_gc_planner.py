"""GC plans separate discovery from destructive authorization.

Contract: a scan may propose exact expired resources, but it cannot remove
catalog rows or storage bytes. Approval requires an independently stored,
verified backup and finalization waits through the quarantine window.
"""

from __future__ import annotations

import json
import logging
from dataclasses import replace
from datetime import timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy import event
from sqlalchemy.orm.attributes import set_committed_value
from sqlmodel import Session, select

import app.modules.backups.backup.catalogue as backup_catalogue
import app.modules.backups.backup.contracts as backup_contracts
import app.modules.backups.backup.targets as backup_targets
import app.modules.backups.backup.verification as backup_verification
import app.runtime.maintenance as backup_maintenance
from app.core.config import _overlay
from app.core.errors import ErrorKind, OperationError
from app.core.time import utcnow
from app.db.models import (
    Collection,
    Document,
    DocumentKind,
    FileType,
    GcItem,
    GcRun,
    GcRunState,
    InboxItemState,
    Model,
    RestoreMarker,
)
from app.modules.backups import gc_planner
from app.modules.backups.backup_catalogue import BackupIdentityConflictError
from app.modules.storage.storage_backend.contracts import (
    StorageConfigurationError,
    StorageTier,
)
from app.modules.storage.storage_backend.s3 import S3StorageBackend
from app.modules.storage.storage_deletion import enqueue_owned_key
from app.modules.storage.storage_identity import independent_evidence, s3_target
from tests._statements import StatementLog
from tests.factories import (
    build_collection,
    build_failure_domain_declaration,
    build_file,
    build_inbox_item,
    build_model,
    build_user,
    detached_collection,
    detached_file,
    store_owned_bytes,
)
from tests.factories.library_scale import build_library_at_scale


def _expired_model(session: Session, slug: str) -> Model:
    row = build_model(session, name=slug, slug=slug)
    row.deleted_at = utcnow() - timedelta(days=31)
    session.add(row)
    session.commit()
    session.refresh(row)
    return row


class _Factory:
    def __init__(self, session: Session) -> None:
        self.session = session

    def scoped_session(self):
        session = self.session

        class _Context:
            def __enter__(self):
                return session

            def __exit__(self, *_args):
                return False

        return _Context()


def _evidence() -> tuple[dict, dict]:
    evidence = independent_evidence(
        gc_planner.get_backend().storage_target,
        s3_target(endpoint="", bucket="backups"),
    )
    assert evidence is not None
    return evidence


def _witness(name: str = "backup") -> gc_planner.BackupWitness:
    return gc_planner.BackupWitness(
        backup_id=name,
        source_ref=f"source-{name}",
        provider_ref="e" * 64,
        archive_sha256="b" * 64,
        verified_at=utcnow(),
        active_identity_evidence=_evidence()[0],
        backup_identity_evidence=_evidence()[1],
    )


def _approved_run(
    session: Session,
    monkeypatch: pytest.MonkeyPatch,
    *,
    slug: str,
) -> tuple[Model, GcRun]:
    admin = build_user(session, f"admin-{slug}", superuser=True)
    candidate = _expired_model(session, slug)
    run = gc_planner.create_plan(session, retention_days=30, requested_by=admin.id)
    monkeypatch.setattr(gc_planner, "find_backup_witness", lambda: _witness(slug))
    gc_planner.approve_plan(session, run.id, run.digest, admin.id)
    return candidate, run


class TestCreateGcPlan:
    def test_negative_retention_disables_gc(self, db_session: Session) -> None:
        with pytest.raises(gc_planner.GcSafetyError, match="gc_retention_disabled"):
            gc_planner.create_plan(db_session, retention_days=-1, requested_by=None)

    def test_preview_is_durable_without_deleting_the_candidate(
        self, db_session: Session
    ) -> None:
        admin = build_user(db_session, "gc-preview-admin", superuser=True)
        candidate = _expired_model(db_session, "gc-preview")

        run = gc_planner.create_plan(
            db_session, retention_days=30, requested_by=admin.id
        )

        assert run.state == GcRunState.PREVIEW
        assert run.resource_count == 1
        assert len(run.digest) == 64
        assert db_session.get(Model, candidate.id) is not None

    def test_automatic_batch_is_capped_to_one_percent_of_the_library(
        self, db_session, make_model, make_document, make_file
    ):
        expired = utcnow() - timedelta(days=31)
        make_model(trashed=expired + timedelta(hours=1))
        first = make_model(trashed=expired)
        tied = make_model(trashed=expired)
        make_file(tied, trashed=expired - timedelta(days=1))
        make_document(model_id=tied.id, deleted_at=expired - timedelta(days=1))
        standalone = make_document(deleted_at=expired)
        build_library_at_scale(db_session, collections=1, models=197)

        run = gc_planner.create_plan(db_session, retention_days=30, requested_by=None)

        assert run.candidate_pool_count == 4
        assert run.resource_count == 2
        assert [
            (item.resource_kind, item.resource_id)
            for item in gc_planner._items(db_session, run.id)
        ] == [("document", standalone.id), ("model", first.id)]

    def test_bounds_model_reads_to_the_preview(self, db_session, make_model, make_file):
        expired = utcnow() - timedelta(days=31)
        first = make_model(trashed=expired)
        make_file(first, size_bytes=123)
        with StatementLog().recording() as small:
            initial = gc_planner.create_plan(
                db_session, retention_days=30, requested_by=None
            )
        gc_planner.abort_plan(db_session, initial.id)
        tail = [make_model(trashed=expired) for _ in range(9)]

        with StatementLog().recording() as large:
            run = gc_planner.create_plan(
                db_session, retention_days=30, requested_by=None
            )

        assert run.candidate_pool_count == 1 + len(tail)
        assert (run.resource_count, run.key_count, run.size_bytes) == (1, 4, 123)
        assert large.count == small.count
        assert large.max_bound_parameters == small.max_bound_parameters

    def test_defers_models_outside_the_preview_without_loading_them(
        self, db_session, make_model, make_file, make_document
    ):
        expired = utcnow() - timedelta(days=31)
        first = make_model(trashed=expired)
        first_id = first.id
        tail = [make_model(trashed=expired) for _ in range(25)]
        make_file(tail[-1], trashed=expired - timedelta(days=1))
        make_document(model_id=tail[-1].id, deleted_at=expired - timedelta(days=1))
        db_session.expunge_all()
        loaded = []

        def track_model(session, instance):
            if isinstance(instance, Model):
                loaded.append(instance.id)

        event.listen(db_session, "loaded_as_persistent", track_model)
        try:
            run = gc_planner.create_plan(
                db_session, retention_days=30, requested_by=None
            )
        finally:
            event.remove(db_session, "loaded_as_persistent", track_model)

        assert run.id is not None
        assert run.candidate_pool_count == 26
        assert [
            (item.resource_kind, item.resource_id)
            for item in gc_planner._items(db_session, run.id)
        ] == [("model", first_id)]
        assert len(loaded) <= 25

    @pytest.mark.parametrize(
        ("file_count", "file_size", "expected_totals"),
        [
            (24, 1, (3, 100, 25)),
            (25, 1, (1, 4, 1)),
            (1, 2**30 - 1, (3, 8, 2**30)),
            (1, 2**30, (1, 4, 1)),
        ],
    )
    def test_stops_at_the_first_model_over_budget(
        self, db_session, make_model, make_file, file_count, file_size, expected_totals
    ):
        expired = utcnow() - timedelta(days=31)
        make_file(make_model(trashed=expired), size_bytes=1)
        second = make_model(trashed=expired)
        _files = [make_file(second, size_bytes=file_size) for _ in range(file_count)]
        make_model(trashed=expired)
        build_library_at_scale(db_session, collections=1, models=297)

        run = gc_planner.create_plan(db_session, retention_days=30, requested_by=None)

        assert run.candidate_pool_count == 3
        assert (run.resource_count, run.key_count, run.size_bytes) == expected_totals

    def test_reaches_a_model_after_a_deferred_collection(
        self, db_session, make_collection, make_model, make_file
    ):
        expired = utcnow() - timedelta(days=32)
        parent = make_collection(trashed=expired - timedelta(days=1))
        make_collection(parent=parent, trashed=expired + timedelta(days=1))
        model = make_model(trashed=expired)
        make_file(model, size_bytes=42)

        run = gc_planner.create_plan(db_session, retention_days=30, requested_by=None)

        assert run.candidate_pool_count == 3
        assert [
            (item.resource_kind, item.resource_id, item.key_count, item.size_bytes)
            for item in gc_planner._items(db_session, run.id)
        ] == [("model", model.id, 4, 42)]

    def test_refuses_a_second_active_plan(self, db_session: Session) -> None:
        admin = build_user(db_session, "gc-single-plan-admin", superuser=True)
        _expired_model(db_session, "gc-single-plan")
        gc_planner.create_plan(db_session, retention_days=30, requested_by=admin.id)

        with pytest.raises(gc_planner.GcSafetyError, match="gc_plan_active"):
            gc_planner.create_plan(db_session, retention_days=30, requested_by=admin.id)

    @pytest.mark.parametrize("earlier_days", [29, 32])
    def test_refuses_a_row_this_session_read_before_it_was_trashed(
        self, db_session, make_model, earlier_days
    ):
        make_model(trashed=utcnow() - timedelta(days=earlier_days))
        model = make_model(trashed=utcnow() - timedelta(days=31))
        set_committed_value(model, "deleted_at", None)

        with pytest.raises(gc_planner.GcSafetyError) as raised:
            gc_planner.create_plan(db_session, retention_days=30, requested_by=None)

        assert str(raised.value) == "gc_candidate_changed"
        assert db_session.exec(select(GcRun)).all() == []

    def test_candidate_metrics_include_the_chosen_cover(
        self, db_session, make_model, make_model_cover
    ):
        model = make_model(trashed=True)
        make_model_cover(model, size_bytes=512)

        candidate = gc_planner._model_candidate(db_session, model)

        assert candidate.key_count == 1
        assert candidate.size_bytes == 512

    def test_print_photos_count_by_their_bytes(
        self, db_session, make_model, make_file, make_print_job, make_print_photo
    ):
        model = make_model(trashed=True)
        artifact = make_file(model, external=True)
        for size in (300, 212):
            make_print_photo(make_print_job(artifact), size_bytes=size)

        candidate = gc_planner._model_candidate(db_session, model)

        assert candidate.key_count == 0
        assert candidate.size_bytes == 512

    def test_an_expired_revision_counts_its_print_photos(
        self, db_session, make_model, make_file, make_print_job, make_print_photo
    ):
        model = make_model()
        expired = utcnow() - timedelta(days=31)
        artifact = make_file(model, external=True, deleted_at=expired)
        make_print_photo(make_print_job(artifact), size_bytes=300)
        make_print_photo(make_print_job(make_file(model)), size_bytes=999)

        run = gc_planner.create_plan(db_session, retention_days=30, requested_by=None)

        [item] = db_session.exec(select(GcItem).where(GcItem.run_id == run.id))
        assert (item.resource_kind, item.resource_id) == ("file", artifact.id)
        assert item.size_bytes == 300

    def test_a_trashed_model_counts_the_projects_of_its_revisions(
        self, db_session, make_model, make_file, make_revision_project
    ):
        model = make_model(trashed=True)
        for size in (300, 212):
            make_revision_project(make_file(model, external=True), size_bytes=size)

        candidate = gc_planner._model_candidate(db_session, model)

        assert (candidate.key_count, candidate.size_bytes) == (2, 512)

    def test_an_expired_revision_counts_its_own_project(
        self, db_session, make_model, make_file, make_revision_project
    ):
        model = make_model()
        expired = utcnow() - timedelta(days=31)
        artifact = make_file(model, external=True, deleted_at=expired)
        make_revision_project(artifact, size_bytes=300)
        make_revision_project(make_file(model), size_bytes=999)

        run = gc_planner.create_plan(db_session, retention_days=30, requested_by=None)

        [item] = db_session.exec(select(GcItem).where(GcItem.run_id == run.id))
        assert (item.resource_id, item.size_bytes) == (artifact.id, 300)

    def test_candidate_metrics_count_owned_storage_evidence(
        self, db_session: Session
    ) -> None:
        expired = utcnow() - timedelta(days=31)
        model = build_model(db_session, name="metrics", slug="gc-metrics")
        model.deleted_at = expired
        owned = build_file(
            db_session,
            model,
            filename="owned.stl",
            size_bytes=123,
            sha256="1" * 64,
        )
        external = build_file(
            db_session,
            model,
            filename="external.stl",
            size_bytes=999,
            sha256="2" * 64,
            external=True,
        )
        document = Document(
            name="Manual",
            kind=DocumentKind.MARKDOWN,
            body=(
                "/api/v1/documents/5/images/"
                + "a" * 64
                + ".png /api/v1/documents/99/images/"
                + "b" * 64
                + ".png"
            ),
            filename="manual.md",
            deleted_at=expired,
        )
        collection = build_collection(
            db_session,
            name="Collection",
            slug="gc-collection-metrics",
            readme="",
            deleted_at=expired,
        )
        db_session.add_all([model, owned, external, document])
        db_session.commit()
        db_session.refresh(document)
        document.body = f"/api/v1/documents/{document.id}/images/{'a' * 64}.png"
        db_session.refresh(collection)
        collection.readme = (
            f"/api/v1/collections/{collection.id}/images/{'c' * 64}.webp"
        )
        collection.cover_selection = {"kind": "image", "filename": f"{'d' * 64}.webp"}
        db_session.add_all([document, collection])
        db_session.commit()

        model_candidate = gc_planner._model_candidate(db_session, model)  # noqa: SLF001
        document_candidate = gc_planner._document_candidate(document)  # noqa: SLF001
        collection_candidate = gc_planner._collection_candidate(collection)  # noqa: SLF001

        assert model_candidate.key_count == 4
        assert model_candidate.size_bytes == 123
        assert gc_planner._file_metrics(external) == (0, 0)  # noqa: SLF001
        assert document_candidate.key_count == 2
        assert collection_candidate.key_count == 2

    def test_batch_limits_stop_before_unsafe_candidates(
        self, db_session: Session
    ) -> None:
        deleted_at = utcnow() - timedelta(days=31)
        safe = gc_planner._Candidate("model", 1, deleted_at, 1, 1)  # noqa: SLF001
        too_many_keys = gc_planner._Candidate(  # noqa: SLF001
            "model",
            2,
            deleted_at,
            gc_planner._MAX_KEYS,
            1,  # noqa: SLF001
        )
        too_many_bytes = gc_planner._Candidate(  # noqa: SLF001
            "model",
            3,
            deleted_at,
            1,
            gc_planner._MAX_BYTES + 1,  # noqa: SLF001
        )

        assert gc_planner._select_bounded(  # noqa: SLF001
            db_session, [safe, too_many_keys]
        ) == [safe]
        assert (
            gc_planner._select_bounded(  # noqa: SLF001
                db_session, [too_many_bytes]
            )
            == []
        )

    def test_leaves_out_a_collection_an_active_import_targets(
        self, db_session: Session, caplog: pytest.LogCaptureFixture
    ) -> None:
        owner = build_user(db_session, "gc-import-owner")
        target = build_collection(
            db_session, "Target", trashed=utcnow() - timedelta(days=31)
        )
        build_inbox_item(
            db_session,
            owner,
            state=InboxItemState.REVIEW,
            target_collection_id=target.id,
        )

        with caplog.at_level(logging.WARNING):
            run = gc_planner.create_plan(
                db_session, retention_days=30, requested_by=None
            )

        assert run.candidate_pool_count == 0
        assert [
            record.reason
            for record in caplog.records
            if record.getMessage() == "gc skipped blocked collection"
        ] == ["collection_has_active_imports"]

    def test_leaves_out_the_parent_of_a_blocked_child(
        self, db_session: Session
    ) -> None:
        owner = build_user(db_session, "gc-tree-owner")
        expired = utcnow() - timedelta(days=31)
        parent = build_collection(db_session, "Parent", trashed=expired)
        child = build_collection(db_session, "Child", parent=parent, trashed=expired)
        build_inbox_item(
            db_session,
            owner,
            state=InboxItemState.CAPTURED,
            target_collection_id=child.id,
        )

        run = gc_planner.create_plan(db_session, retention_days=30, requested_by=None)

        assert run.candidate_pool_count == 0

    def test_a_one_resource_plan_takes_the_child_before_its_parent(
        self, db_session: Session
    ) -> None:
        expired = utcnow() - timedelta(days=31)
        parent = build_collection(db_session, "Parent", trashed=expired)
        child = build_collection(db_session, "Child", parent=parent, trashed=expired)

        run = gc_planner.create_plan(db_session, retention_days=30, requested_by=None)

        assert [
            (item.resource_kind, item.resource_id)
            for item in gc_planner._items(db_session, run.id)
        ] == [("collection", child.id)]

    def test_leaves_out_a_model_one_day_inside_its_retention(
        self, db_session: Session
    ) -> None:
        build_model(db_session, "gc-inside", deleted_at=utcnow() - timedelta(days=44))

        run = gc_planner.create_plan(db_session, retention_days=45, requested_by=None)

        assert run.resource_count == 0


class TestApproveGcPlan:
    def test_rechecks_a_candidate_restored_during_backup_verification(
        self, db_session: Session, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        admin = build_user(db_session, "gc-concurrent-restore-admin", superuser=True)
        candidate = _expired_model(db_session, "gc-concurrent-restore")
        run = gc_planner.create_plan(
            db_session, retention_days=30, requested_by=admin.id
        )

        def verify_witness():
            with Session(db_session.bind) as other:
                restored = other.get(Model, candidate.id)
                assert restored is not None
                restored.deleted_at = None
                other.add(restored)
                other.commit()
            return _witness()

        monkeypatch.setattr(gc_planner, "find_backup_witness", verify_witness)

        with pytest.raises(gc_planner.GcSafetyError, match="gc_candidate_changed"):
            gc_planner.approve_plan(db_session, run.id, run.digest, admin.id)

        db_session.expire_all()
        assert db_session.get(Model, candidate.id).deleted_at is None
        assert db_session.get(GcRun, run.id).state is GcRunState.PREVIEW

    @pytest.mark.parametrize("backup_bucket", ["shared", "different-bucket"])
    def test_same_server_cannot_authorize_gc_through_a_different_role(
        self, db_session: Session, monkeypatch: pytest.MonkeyPatch, backup_bucket: str
    ) -> None:
        for key, value in {
            "s3_bucket": "shared",
            "s3_endpoint_url": "https://shared.example.test",
            "s3_region": "us-east-1",
            "s3_access_key": "active-key",
            "s3_secret_key": "active-secret",
            "s3_root": "vault-prefix",
        }.items():
            monkeypatch.setitem(_overlay, key, value)
        active = S3StorageBackend(check_bucket=False)
        monkeypatch.setattr(
            active, "_capabilities", replace(active.capabilities, verified_delete=True)
        )
        assert active.capabilities.tier is StorageTier.VERIFIED
        monkeypatch.setattr(gc_planner, "get_backend", lambda: active)
        target = backup_targets.BackupS3Target(
            None,
            backup_bucket,
            "signature",
            "e" * 64,
            "https://shared.example.test:443",
        )
        assert target.storage_target is not None
        build_failure_domain_declaration(
            db_session, active.storage_target, failure_domain="active-site"
        )
        if target.storage_target.target_ref != active.storage_target.target_ref:
            build_failure_domain_declaration(
                db_session, target.storage_target, failure_domain="claimed-offsite"
            )
        meta = backup_contracts.BackupMeta(
            id="shared",
            created_at=utcnow().isoformat(),
            size_bytes=10,
            storage_backend="s3",
            file_count=1,
            app_version="0.13.0",
            path="backup-prefix/shared.tar.gz",
            location="s3",
            archive_sha256="b" * 64,
            provider_ref=target.provider_ref,
            source_ref="backup-profile-source",
            namespace="backup-prefix",
        )
        monkeypatch.setattr(backup_targets, "configured_s3_target", lambda: target)
        monkeypatch.setattr(backup_catalogue, "list_backup_sources", lambda: [meta])
        monkeypatch.setattr(
            backup_verification,
            "verify_backup",
            lambda *_args, **_kwargs: pytest.fail(
                "shared storage must be rejected before archive verification"
            ),
        )
        admin = build_user(db_session, "shared-gc-admin", superuser=True)
        candidate = _expired_model(db_session, "shared-candidate")
        run = gc_planner.create_plan(
            db_session, retention_days=30, requested_by=admin.id
        )
        assert run.active_provider_ref != target.provider_ref

        with pytest.raises(gc_planner.GcSafetyError, match="gc_backup_required"):
            gc_planner.approve_plan(db_session, run.id, run.digest, admin.id)

        assert db_session.get(Model, candidate.id) is not None
        assert run.state is GcRunState.PREVIEW

    @pytest.mark.parametrize("configured", [False, True])
    def test_unknown_target_identity_cannot_authorize_gc(
        self, monkeypatch: pytest.MonkeyPatch, configured: bool
    ) -> None:
        candidate = backup_contracts.BackupMeta(
            id="unknown-target",
            created_at=utcnow().isoformat(),
            path="unknown.tar.gz",
            location="s3",
            provider_ref="2" * 64,
            size_bytes=1,
            storage_backend="local",
            file_count=1,
            app_version="0.13.0",
            archive_sha256="a" * 64,
            source_ref="source-ref",
            namespace="backups",
        )
        monkeypatch.setattr(gc_planner, "_active_provider_ref", lambda: "1" * 64)
        monkeypatch.setattr(
            backup_catalogue, "list_backup_sources", lambda: [candidate]
        )
        target = (
            backup_targets.BackupS3Target(None, "backups", "signature", "2" * 64)
            if configured
            else None
        )
        monkeypatch.setattr(backup_targets, "configured_s3_target", lambda: target)
        monkeypatch.setattr(
            backup_verification,
            "verify_backup",
            lambda *_args, **_kwargs: backup_contracts.BackupVerification(
                backup_id=candidate.id,
                valid=True,
                app_compatible=True,
                manifest_version="3",
                checked_members=1,
                findings=[],
            ),
        )

        assert gc_planner.find_backup_witness() is None

    def test_created_at_parser_normalizes_only_valid_time(self) -> None:
        assert gc_planner._parse_created_at("not-a-date") is None  # noqa: SLF001
        parsed = gc_planner._parse_created_at("2026-01-02T03:04:05")  # noqa: SLF001
        assert parsed is not None
        assert parsed.tzinfo is not None

    def test_backup_witness_requires_recent_verified_independent_s3_source(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        active_ref = "1" * 64
        valid_ref = "2" * 64
        base = {
            "size_bytes": 1,
            "storage_backend": "local",
            "file_count": 1,
            "app_version": "0.13.0",
            "archive_sha256": "a" * 64,
            "source_ref": "source-ref",
            "namespace": "backups",
        }
        candidates = [
            backup_contracts.BackupMeta(
                id="local",
                created_at=utcnow().isoformat(),
                path="local.tar.gz",
                location="local",
                provider_ref=valid_ref,
                **base,
            ),
            backup_contracts.BackupMeta(
                id="same-provider",
                created_at=utcnow().isoformat(),
                path="same.tar.gz",
                location="s3",
                provider_ref=active_ref,
                **base,
            ),
            backup_contracts.BackupMeta(
                id="valid-independent",
                created_at=utcnow().isoformat(),
                path="valid.tar.gz",
                location="s3",
                provider_ref=valid_ref,
                **base,
            ),
        ]
        monkeypatch.setattr(gc_planner, "_active_provider_ref", lambda: active_ref)
        monkeypatch.setattr(backup_catalogue, "list_backup_sources", lambda: candidates)
        monkeypatch.setattr(
            backup_targets,
            "configured_s3_target",
            lambda: backup_targets.BackupS3Target(
                None, "backups", "signature", valid_ref, ""
            ),
        )
        monkeypatch.setattr(
            backup_verification,
            "verify_backup",
            lambda backup_id, *, source_ref: backup_contracts.BackupVerification(
                backup_id=backup_id,
                valid=True,
                app_compatible=True,
                manifest_version="3",
                checked_members=1,
                findings=[],
            ),
        )

        witness = gc_planner.find_backup_witness()

        assert witness is not None
        assert witness.backup_id == "valid-independent"
        assert witness.provider_ref == valid_ref

    def test_invalid_backup_verification_is_skipped(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        candidate = backup_contracts.BackupMeta(
            id="invalid",
            created_at=utcnow().isoformat(),
            path="invalid.tar.gz",
            location="s3",
            provider_ref="2" * 64,
            size_bytes=1,
            storage_backend="local",
            file_count=1,
            app_version="0.13.0",
            archive_sha256="a" * 64,
            source_ref="source-ref",
            namespace="backups",
        )
        monkeypatch.setattr(gc_planner, "_active_provider_ref", lambda: "1" * 64)
        monkeypatch.setattr(
            backup_catalogue, "list_backup_sources", lambda: [candidate]
        )
        monkeypatch.setattr(
            backup_verification,
            "verify_backup",
            lambda *_args, **_kwargs: backup_contracts.BackupVerification(
                backup_id="invalid",
                valid=False,
                app_compatible=False,
                manifest_version="3",
                checked_members=0,
                findings=["bad"],
            ),
        )

        assert gc_planner.find_backup_witness() is None

    @pytest.mark.parametrize(
        "failure",
        [
            OperationError("backup_source_unavailable", kind=ErrorKind.UNAVAILABLE),
            FileNotFoundError("unreadable"),
            BackupIdentityConflictError("backup_identity_conflict"),
            StorageConfigurationError("storage_connection_invalid"),
        ],
        ids=["unavailable", "gone", "ambiguous", "misconfigured"],
    )
    def test_an_unreadable_backup_does_not_hide_a_readable_one(
        self, monkeypatch: pytest.MonkeyPatch, failure: Exception
    ) -> None:
        candidates = [
            backup_contracts.BackupMeta(
                id=backup_id,
                created_at=utcnow().isoformat(),
                path=f"{backup_id}.tar.gz",
                location="s3",
                provider_ref="2" * 64,
                size_bytes=1,
                storage_backend="local",
                file_count=1,
                app_version="0.13.0",
                archive_sha256="a" * 64,
                source_ref=backup_id,
                namespace="backups",
            )
            for backup_id in ("unreadable", "readable")
        ]
        monkeypatch.setattr(gc_planner, "_active_provider_ref", lambda: "1" * 64)
        monkeypatch.setattr(backup_catalogue, "list_backup_sources", lambda: candidates)
        monkeypatch.setattr(
            backup_targets,
            "configured_s3_target",
            lambda: backup_targets.BackupS3Target(
                None, "backups", "signature", "2" * 64, ""
            ),
        )

        def verify(backup_id: str, *, source_ref: str):
            if backup_id == "unreadable":
                raise failure
            return backup_contracts.BackupVerification(
                backup_id=backup_id,
                valid=True,
                app_compatible=True,
                manifest_version="3",
                checked_members=1,
                findings=[],
            )

        monkeypatch.setattr(backup_verification, "verify_backup", verify)

        witness = gc_planner.find_backup_witness()

        assert witness is not None
        assert witness.backup_id == "readable"

    @pytest.mark.parametrize(
        ("mutation", "error"),
        [
            ("digest", "gc_digest_changed"),
            ("restore", "gc_restore_generation_changed"),
            ("candidate", "gc_candidate_changed"),
        ],
    )
    def test_approval_revalidates_immutable_catalog_evidence(
        self,
        db_session: Session,
        mutation: str,
        error: str,
    ) -> None:
        admin = build_user(db_session, f"gc-revalidate-{mutation}", superuser=True)
        candidate = _expired_model(db_session, f"gc-revalidate-{mutation}")
        run = gc_planner.create_plan(
            db_session, retention_days=30, requested_by=admin.id
        )
        if mutation == "digest":
            run.digest = "f" * 64
            db_session.add(run)
            db_session.commit()
        elif mutation == "restore":
            db_session.add(
                RestoreMarker(
                    backup_id="restore-after-preview",
                    operation_nonce="restore-after-preview",
                    archive_sha256="a" * 64,
                    state="completed",
                )
            )
            db_session.commit()
        else:
            candidate.purge_token = "another-cleanup"
            db_session.add(candidate)
            db_session.commit()

        with pytest.raises(gc_planner.GcSafetyError, match=error):
            gc_planner.approve_plan(db_session, run.id, run.digest, admin.id)

    def test_approval_requires_an_exact_preview(self, db_session: Session) -> None:
        admin = build_user(db_session, "gc-approval-guards", superuser=True)
        _expired_model(db_session, "gc-approval-guards")
        run = gc_planner.create_plan(
            db_session, retention_days=30, requested_by=admin.id
        )

        with pytest.raises(gc_planner.GcSafetyError, match="gc_plan_not_found"):
            gc_planner.approve_plan(db_session, 999999, run.digest, admin.id)
        with pytest.raises(gc_planner.GcSafetyError, match="gc_digest_mismatch"):
            gc_planner.approve_plan(db_session, run.id, "0" * 64, admin.id)
        run.state = GcRunState.ABORTED
        run.active_slot = None
        db_session.add(run)
        db_session.commit()
        with pytest.raises(gc_planner.GcSafetyError, match="gc_plan_not_preview"):
            gc_planner.approve_plan(db_session, run.id, run.digest, admin.id)

    def test_approval_requires_verified_storage_tier(
        self, db_session: Session, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        admin = build_user(db_session, "gc-tier-admin", superuser=True)
        _expired_model(db_session, "gc-tier")
        run = gc_planner.create_plan(
            db_session, retention_days=30, requested_by=admin.id
        )
        backend = SimpleNamespace(
            capabilities=SimpleNamespace(tier=StorageTier.GUARDED)
        )
        monkeypatch.setattr(gc_planner, "get_backend", lambda: backend)
        monkeypatch.setattr(
            gc_planner, "_active_provider_ref", lambda: run.active_provider_ref
        )

        with pytest.raises(
            gc_planner.GcSafetyError, match="gc_verified_storage_required"
        ):
            gc_planner.approve_plan(db_session, run.id, run.digest, admin.id)

    def test_successful_approval_persists_destructive_evidence(
        self, db_session: Session, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        admin = build_user(db_session, "gc-approved-admin", superuser=True)
        _expired_model(db_session, "gc-approved")
        run = gc_planner.create_plan(
            db_session, retention_days=30, requested_by=admin.id
        )
        witness = _witness("approval")
        monkeypatch.setattr(gc_planner, "find_backup_witness", lambda: witness)

        approved = gc_planner.approve_plan(
            db_session, run.id, run.digest, int(admin.id)
        )

        assert approved.state == GcRunState.QUARANTINED
        assert approved.backup_id == witness.backup_id
        assert approved.backup_source_ref == witness.source_ref
        assert approved.backup_provider_ref == witness.provider_ref
        assert approved.backup_archive_sha256 == witness.archive_sha256
        assert approved.quarantine_until is not None
        assert (
            json.loads(approved.active_identity_evidence)
            == witness.active_identity_evidence
        )
        assert (
            json.loads(approved.backup_identity_evidence)
            == witness.backup_identity_evidence
        )

    def test_refuses_approval_without_a_recent_independent_verified_backup(
        self,
        db_session: Session,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        admin = build_user(db_session, "gc-backup-admin", superuser=True)
        _expired_model(db_session, "gc-needs-backup")
        run = gc_planner.create_plan(
            db_session, retention_days=30, requested_by=admin.id
        )
        monkeypatch.setattr(gc_planner, "find_backup_witness", lambda: None)

        with pytest.raises(gc_planner.GcSafetyError, match="gc_backup_required"):
            gc_planner.approve_plan(db_session, run.id, run.digest, admin.id)

        db_session.refresh(run)
        assert run.state == GcRunState.PREVIEW

    def test_refuses_approval_after_the_storage_provider_changes(
        self, db_session: Session, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        admin = build_user(db_session, "gc-provider-admin", superuser=True)
        _expired_model(db_session, "gc-provider-drift")
        run = gc_planner.create_plan(
            db_session, retention_days=30, requested_by=admin.id
        )
        monkeypatch.setattr(
            gc_planner, "_active_provider_ref", lambda: "provider-that-is-now-active"
        )

        with pytest.raises(gc_planner.GcSafetyError, match="gc_provider_changed"):
            gc_planner.approve_plan(db_session, run.id, run.digest, admin.id)

    def test_approval_quarantines_for_the_configured_days(
        self, db_session: Session, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setitem(_overlay, "gc_quarantine_days", 9)

        _, run = _approved_run(db_session, monkeypatch, slug="gc-quarantine-length")

        assert run.approved_at is not None
        assert run.quarantine_until is not None
        assert run.quarantine_until - run.approved_at == timedelta(days=9)


class TestFinalizeGcPlan:
    def test_rechecks_a_candidate_restored_during_backup_reverification(
        self, db_session: Session, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        candidate, run = _approved_run(
            db_session, monkeypatch, slug="gc-restore-during-finalize"
        )
        run.quarantine_until = utcnow() - timedelta(seconds=1)
        db_session.add(run)
        db_session.commit()

        def reverify(_run):
            with Session(db_session.bind) as other:
                restored = other.get(Model, candidate.id)
                assert restored is not None
                restored.deleted_at = None
                other.add(restored)
                other.commit()

        monkeypatch.setattr(gc_planner, "_reverify_backup", reverify)

        with pytest.raises(gc_planner.GcSafetyError, match="gc_candidate_changed"):
            gc_planner.finalize_plan(db_session, run.id)

        db_session.expire_all()
        assert db_session.get(Model, candidate.id).deleted_at is None

    @pytest.mark.parametrize(
        "mutation",
        [
            "domain",
            "revision",
            "withdrawal",
            "legacy-approval",
            "target",
            "archive",
            "compatibility",
            "unreadable",
            "active-tier",
        ],
    )
    def test_identity_drift_leaves_candidates_restorable(
        self, db_session: Session, monkeypatch: pytest.MonkeyPatch, mutation: str
    ) -> None:
        admin = build_user(db_session, "gc-domain-admin", superuser=True)
        candidate = _expired_model(db_session, f"gc-domain-{mutation}")
        target = backup_targets.BackupS3Target(
            None, "backups", "signature", "e" * 64, "https://offsite.example.test"
        )
        assert target.storage_target is not None
        declaration = build_failure_domain_declaration(
            db_session, target.storage_target
        )
        meta = backup_contracts.BackupMeta(
            id="backup",
            created_at=utcnow().isoformat(),
            size_bytes=10,
            storage_backend="local",
            file_count=1,
            app_version="0.13.0",
            path="backup.tar.gz",
            location="s3",
            archive_sha256="b" * 64,
            provider_ref=target.provider_ref,
            source_ref="source-ref",
            namespace="backups",
        )
        verification = backup_contracts.BackupVerification(
            "backup", True, True, "3", 1, []
        )
        monkeypatch.setattr(backup_targets, "configured_s3_target", lambda: target)
        monkeypatch.setattr(backup_catalogue, "list_backup_sources", lambda: [meta])
        monkeypatch.setattr(
            backup_verification, "verify_backup", lambda *_args, **_kwargs: verification
        )
        run = gc_planner.create_plan(
            db_session, retention_days=30, requested_by=admin.id
        )
        gc_planner.approve_plan(db_session, run.id, run.digest, admin.id)
        run.quarantine_until = utcnow() - timedelta(seconds=1)
        if mutation == "domain":
            declaration.failure_domain = "shared-site"
        elif mutation == "revision":
            declaration.revision = "c" * 32
        elif mutation == "withdrawal":
            db_session.delete(declaration)
        elif mutation == "legacy-approval":
            run.backup_identity_evidence = None
        elif mutation == "target":
            target = replace(target, endpoint="https://elsewhere.example.test")
        elif mutation == "archive":
            meta.archive_sha256 = "c" * 64
        elif mutation == "compatibility":
            verification.app_compatible = False
        elif mutation == "unreadable":

            def unreadable(*_args, **_kwargs):
                raise OperationError(
                    "backup_source_unavailable", kind=ErrorKind.UNAVAILABLE
                )

            monkeypatch.setattr(backup_verification, "verify_backup", unreadable)
        else:
            backend = gc_planner.get_backend()
            monkeypatch.setattr(
                backend,
                "_capabilities",
                replace(backend.capabilities, verified_delete=False),
            )
        if mutation in {"domain", "revision"}:
            db_session.add(declaration)
        db_session.add(run)
        db_session.commit()

        with pytest.raises(
            gc_planner.GcSafetyError,
            match="gc_(identity_evidence_changed|backup_witness_invalid|backup_witness_missing|verified_storage_required)",
        ):
            gc_planner.finalize_plan(db_session, run.id)

        db_session.expire_all()
        assert db_session.get(Model, candidate.id) is not None
        assert db_session.get(GcRun, run.id).state == GcRunState.BLOCKED

    def test_only_quarantined_plans_can_finalize(self, db_session: Session) -> None:
        with pytest.raises(gc_planner.GcSafetyError, match="gc_plan_not_found"):
            gc_planner.finalize_plan(db_session, 999999)

        run = gc_planner.create_plan(db_session, retention_days=30, requested_by=None)
        with pytest.raises(gc_planner.GcSafetyError, match="gc_plan_not_quarantined"):
            gc_planner.finalize_plan(db_session, run.id)

    def test_quarantine_deadline_blocks_finalization_without_touching_data(
        self,
        db_session: Session,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        admin = build_user(db_session, "gc-quarantine-admin", superuser=True)
        candidate = _expired_model(db_session, "gc-quarantine")
        run = gc_planner.create_plan(
            db_session, retention_days=30, requested_by=admin.id
        )
        witness = gc_planner.BackupWitness(
            backup_id="backup-1",
            source_ref="source-1",
            provider_ref="f" * 64,
            archive_sha256="a" * 64,
            verified_at=utcnow(),
            active_identity_evidence=_evidence()[0],
            backup_identity_evidence=_evidence()[1],
        )
        monkeypatch.setattr(gc_planner, "find_backup_witness", lambda: witness)
        gc_planner.approve_plan(db_session, run.id, run.digest, admin.id)

        with pytest.raises(gc_planner.GcSafetyError, match="gc_quarantine_active"):
            gc_planner.finalize_plan(db_session, run.id)

        assert db_session.get(Model, candidate.id) is not None

    def test_finalizes_only_the_unchanged_plan_after_quarantine(
        self,
        db_session: Session,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        admin = build_user(db_session, "gc-finalize-admin", superuser=True)
        candidate = _expired_model(db_session, "gc-finalize")
        run = gc_planner.create_plan(
            db_session, retention_days=30, requested_by=admin.id
        )
        witness = gc_planner.BackupWitness(
            backup_id="backup-finalize",
            source_ref="source-finalize",
            provider_ref="e" * 64,
            archive_sha256="b" * 64,
            verified_at=utcnow(),
            active_identity_evidence=_evidence()[0],
            backup_identity_evidence=_evidence()[1],
        )
        monkeypatch.setattr(gc_planner, "find_backup_witness", lambda: witness)
        gc_planner.approve_plan(db_session, run.id, run.digest, admin.id)
        run.quarantine_until = utcnow() - timedelta(seconds=1)
        db_session.add(run)
        db_session.commit()
        monkeypatch.setattr(gc_planner, "_reverify_backup", lambda _run: None)

        finalized = gc_planner.finalize_plan(db_session, run.id)

        assert finalized.state == GcRunState.COMPLETED
        assert db_session.get(Model, candidate.id) is None

    def test_finalizes_an_expired_parent_with_its_expired_child(
        self,
        db_session: Session,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        admin = build_user(db_session, "gc-tree-admin", superuser=True)
        # A library of 200 Models lets a plan take two resources.
        for index in range(200):
            build_model(db_session, name=f"gc-tree-{index}", slug=f"gc-tree-{index}")
        expired = utcnow() - timedelta(days=31)
        parent = build_collection(db_session, "Parent", trashed=expired)
        child = build_collection(db_session, "Child", parent=parent, trashed=expired)
        ids = (parent.id, child.id)
        run = gc_planner.create_plan(
            db_session, retention_days=30, requested_by=admin.id
        )
        monkeypatch.setattr(gc_planner, "find_backup_witness", lambda: _witness())
        gc_planner.approve_plan(db_session, run.id, run.digest, admin.id)
        run.quarantine_until = utcnow() - timedelta(seconds=1)
        db_session.add(run)
        db_session.commit()
        monkeypatch.setattr(gc_planner, "_reverify_backup", lambda _run: None)

        finalized = gc_planner.finalize_plan(db_session, run.id)

        assert finalized.state == GcRunState.COMPLETED
        db_session.expire_all()
        assert [db_session.get(Collection, cid) for cid in ids] == [None, None]

    @pytest.mark.parametrize(
        ("result", "state", "error"),
        [
            (
                SimpleNamespace(blocked=1, pending=0, completed=0),
                GcRunState.BLOCKED,
                "gc_storage_delete_blocked",
            ),
            (
                SimpleNamespace(blocked=0, pending=1, completed=0),
                GcRunState.FINALIZING,
                "gc_storage_delete_pending",
            ),
        ],
    )
    def test_storage_outbox_result_never_overstates_completion(
        self,
        db_session: Session,
        monkeypatch: pytest.MonkeyPatch,
        result: SimpleNamespace,
        state: GcRunState,
        error: str,
    ) -> None:
        _candidate, run = _approved_run(
            db_session, monkeypatch, slug=f"gc-outbox-{state.value}"
        )
        run.quarantine_until = utcnow() - timedelta(seconds=1)
        db_session.add(run)
        db_session.commit()
        monkeypatch.setattr(gc_planner, "_reverify_backup", lambda _run: None)
        monkeypatch.setattr(
            "app.modules.storage.storage_deletion.process_storage_delete_intents",
            lambda **_kwargs: result,
        )

        finalized = gc_planner.finalize_plan(db_session, run.id)

        assert finalized.state == state
        assert finalized.last_error == error

    @pytest.mark.parametrize(
        ("resource", "function_name"),
        [
            (
                Document(name="D", kind=DocumentKind.MARKDOWN, deleted_at=utcnow()),
                "hard_delete_document",
            ),
            (
                detached_file(
                    model_id=1,
                    path="owned.stl",
                    original_filename="owned.stl",
                    file_type=FileType.STL,
                    size_bytes=1,
                    sha256="0" * 64,
                    deleted_at=utcnow(),
                ),
                "hard_delete_file",
            ),
            (
                detached_collection(
                    name="C",
                    slug="gc-finalize-collection",
                    path="gc-finalize-collection",
                    deleted_at=utcnow(),
                ),
                "hard_delete_collection",
            ),
        ],
    )
    def test_finalize_dispatches_each_resource_to_its_safe_deleter(
        self,
        db_session: Session,
        monkeypatch: pytest.MonkeyPatch,
        resource: object,
        function_name: str,
    ) -> None:
        run = GcRun(
            digest="0" * 64,
            retention_days=30,
            cutoff_at=utcnow(),
            state=GcRunState.QUARANTINED,
            quarantine_until=utcnow() - timedelta(seconds=1),
            active_provider_ref="a" * 64,
            restore_generation="b" * 64,
        )
        db_session.add(run)
        db_session.commit()
        db_session.refresh(run)
        item = SimpleNamespace(resource_kind="test", resource_id=1)
        called: list[object] = []
        monkeypatch.setattr(gc_planner, "_revalidate_plan", lambda *_args: [item])
        monkeypatch.setattr(gc_planner, "_reverify_backup", lambda _run: None)
        monkeypatch.setattr(gc_planner, "_resource", lambda *_args: resource)
        monkeypatch.setattr(
            f"app.modules.library.trash.{function_name}",
            lambda _session, row, *, prepared_deletions: called.append(row),
        )
        monkeypatch.setattr(
            "app.modules.storage.storage_deletion.process_storage_delete_intents",
            lambda **_kwargs: SimpleNamespace(blocked=0, pending=0, completed=0),
        )

        finalized = gc_planner.finalize_plan(db_session, run.id)

        assert called == [resource]
        assert finalized.state == GcRunState.COMPLETED

    def test_unexpected_finalization_failure_blocks_with_evidence(
        self, db_session: Session, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _candidate, run = _approved_run(
            db_session, monkeypatch, slug="gc-finalize-failure"
        )
        run.quarantine_until = utcnow() - timedelta(seconds=1)
        db_session.add(run)
        db_session.commit()
        monkeypatch.setattr(gc_planner, "_reverify_backup", lambda _run: None)

        def crash(*_args, **_kwargs):
            raise RuntimeError("deleter crashed")

        monkeypatch.setattr("app.modules.library.trash.hard_delete_model", crash)

        with pytest.raises(gc_planner.GcSafetyError, match="gc_finalization_failed"):
            gc_planner.finalize_plan(db_session, run.id)

        db_session.refresh(run)
        assert run.state == GcRunState.BLOCKED
        assert run.active_slot is None
        assert run.last_error == "deleter crashed"


class TestBackupReverification:
    def _run(self) -> GcRun:
        return GcRun(
            digest="0" * 64,
            retention_days=30,
            cutoff_at=utcnow(),
            active_provider_ref="a" * 64,
            restore_generation="b" * 64,
            backup_id="backup",
            backup_source_ref="source",
            backup_provider_ref="e" * 64,
            backup_archive_sha256="f" * 64,
            active_identity_evidence=json.dumps(
                _evidence()[0], sort_keys=True, separators=(",", ":")
            ),
            backup_identity_evidence=json.dumps(
                _evidence()[1], sort_keys=True, separators=(",", ":")
            ),
        )

    def test_missing_or_same_provider_witness_is_invalid(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        run = self._run()
        run.backup_id = None
        with pytest.raises(gc_planner.GcSafetyError, match="gc_backup_witness_invalid"):
            gc_planner._reverify_backup(run)  # noqa: SLF001

        run = self._run()
        monkeypatch.setattr(
            gc_planner, "_active_provider_ref", lambda: run.backup_provider_ref
        )
        with pytest.raises(gc_planner.GcSafetyError, match="gc_backup_witness_invalid"):
            gc_planner._reverify_backup(run)  # noqa: SLF001

    def test_missing_or_invalid_backup_source_fails_closed(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        run = self._run()
        monkeypatch.setattr(gc_planner, "_active_provider_ref", lambda: "1" * 64)
        monkeypatch.setattr(backup_catalogue, "list_backup_sources", lambda: [])
        with pytest.raises(gc_planner.GcSafetyError, match="gc_backup_witness_missing"):
            gc_planner._reverify_backup(run)  # noqa: SLF001

        meta = backup_contracts.BackupMeta(
            id="backup",
            created_at=utcnow().isoformat(),
            path="backup.tar.gz",
            location="s3",
            provider_ref="e" * 64,
            size_bytes=1,
            storage_backend="local",
            file_count=1,
            app_version="0.13.0",
            archive_sha256="f" * 64,
            source_ref="source",
            namespace="backups",
        )
        monkeypatch.setattr(backup_catalogue, "list_backup_sources", lambda: [meta])
        monkeypatch.setattr(
            backup_targets,
            "configured_s3_target",
            lambda: backup_targets.BackupS3Target(
                None, "backups", "signature", "e" * 64, ""
            ),
        )
        monkeypatch.setattr(
            backup_verification,
            "verify_backup",
            lambda *_args, **_kwargs: backup_contracts.BackupVerification(
                backup_id="backup",
                valid=False,
                app_compatible=True,
                manifest_version="3",
                checked_members=0,
                findings=["invalid"],
            ),
        )
        with pytest.raises(gc_planner.GcSafetyError, match="gc_backup_witness_invalid"):
            gc_planner._reverify_backup(run)  # noqa: SLF001


class TestAbortGcPlan:
    def test_missing_or_terminal_plan_cannot_be_aborted(
        self, db_session: Session
    ) -> None:
        with pytest.raises(gc_planner.GcSafetyError, match="gc_plan_not_found"):
            gc_planner.abort_plan(db_session, 999999)

        run = gc_planner.create_plan(db_session, retention_days=30, requested_by=None)
        run.state = GcRunState.COMPLETED
        run.active_slot = None
        db_session.add(run)
        db_session.commit()
        with pytest.raises(gc_planner.GcSafetyError, match="gc_plan_not_abortable"):
            gc_planner.abort_plan(db_session, run.id)

    def test_abort_keeps_every_candidate_restorable(self, db_session: Session) -> None:
        admin = build_user(db_session, "gc-abort-admin", superuser=True)
        candidate = _expired_model(db_session, "gc-abort")
        run = gc_planner.create_plan(
            db_session, retention_days=30, requested_by=admin.id
        )

        aborted = gc_planner.abort_plan(db_session, run.id)

        assert aborted.state == GcRunState.ABORTED
        assert db_session.get(Model, candidate.id) is not None


class TestScheduledGc:
    @pytest.mark.parametrize(
        "retention_days", [30, -1], ids=["expiry-enabled", "expiry-disabled"]
    )
    def test_hourly_run_reclaims_manual_deletions_without_an_approved_plan(
        self, db_session, local_storage, retention_days
    ) -> None:
        backend = gc_planner.get_backend()
        key = backend.thumbnail_key(905)
        store_owned_bytes(db_session, backend, key, b"retired thumbnail")
        assert enqueue_owned_key(db_session, backend, key)
        db_session.commit()
        assert backend.read_bytes(key) == b"retired thumbnail"

        gc_planner.run_scheduled_gc(retention_days=retention_days)

        assert not backend.exists(key)

    def test_scheduler_pauses_during_restore_or_disabled_retention(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(backup_maintenance, "restore_in_progress", lambda: True)
        assert gc_planner.run_scheduled_gc(retention_days=30)["gc_candidates"] == 0

        monkeypatch.setattr(backup_maintenance, "restore_in_progress", lambda: False)
        assert gc_planner.run_scheduled_gc(retention_days=-1)["gc_candidates"] == 0

    def test_hourly_run_only_creates_a_preview(
        self, db_session: Session, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        candidate = _expired_model(db_session, "gc-hourly-preview")

        monkeypatch.setattr(
            gc_planner, "get_session_factory", lambda: _Factory(db_session)
        )

        result = gc_planner.run_scheduled_gc(retention_days=30)

        assert result["rows"] == 0
        assert result["gc_candidates"] == 1
        assert db_session.get(Model, candidate.id) is not None

    def test_hourly_run_retries_a_finalizing_storage_outbox(
        self, db_session: Session, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        admin = build_user(db_session, "gc-retry-admin", superuser=True)
        run = gc_planner.create_plan(
            db_session, retention_days=30, requested_by=admin.id
        )
        run.state = GcRunState.FINALIZING
        db_session.add(run)
        db_session.commit()

        monkeypatch.setattr(
            gc_planner, "get_session_factory", lambda: _Factory(db_session)
        )
        monkeypatch.setattr(
            "app.modules.storage.storage_deletion.process_storage_delete_intents",
            lambda **_kwargs: SimpleNamespace(blocked=0, pending=0, completed=1),
        )

        result = gc_planner.run_scheduled_gc(retention_days=30)

        db_session.refresh(run)
        assert result["rows"] == run.resource_count
        assert run.state == GcRunState.COMPLETED
        assert run.active_slot is None

    @pytest.mark.parametrize(
        ("outbox", "state", "error"),
        [
            (
                SimpleNamespace(blocked=1, pending=0, completed=0),
                GcRunState.BLOCKED,
                "gc_storage_delete_blocked",
            ),
            (
                SimpleNamespace(blocked=0, pending=1, completed=0),
                GcRunState.FINALIZING,
                "gc_storage_delete_pending",
            ),
        ],
    )
    def test_hourly_retry_preserves_blocked_or_pending_outbox_state(
        self,
        db_session: Session,
        monkeypatch: pytest.MonkeyPatch,
        outbox: SimpleNamespace,
        state: GcRunState,
        error: str,
    ) -> None:
        run = gc_planner.create_plan(db_session, retention_days=30, requested_by=None)
        run.state = GcRunState.FINALIZING
        db_session.add(run)
        db_session.commit()
        monkeypatch.setattr(
            gc_planner, "get_session_factory", lambda: _Factory(db_session)
        )
        monkeypatch.setattr(
            "app.modules.storage.storage_deletion.process_storage_delete_intents",
            lambda **_kwargs: outbox,
        )

        result = gc_planner.run_scheduled_gc(retention_days=30)

        db_session.refresh(run)
        assert result["rows"] == 0
        assert run.state == state
        assert run.last_error == error

    def test_hourly_empty_preview_completes_without_approval(
        self, db_session: Session, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(
            gc_planner, "get_session_factory", lambda: _Factory(db_session)
        )

        result = gc_planner.run_scheduled_gc(retention_days=30)

        run = db_session.get(GcRun, result["gc_plan_id"])
        assert run is not None
        assert run.resource_count == 0
        assert run.state == GcRunState.COMPLETED
        assert run.active_slot is None

    def test_hourly_scheduler_waits_on_preview_without_approving_it(
        self, db_session: Session, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        candidate = _expired_model(db_session, "gc-scheduled-wait")
        run = gc_planner.create_plan(
            db_session, retention_days=30, requested_by=None, scheduled=True
        )
        monkeypatch.setattr(
            gc_planner, "get_session_factory", lambda: _Factory(db_session)
        )

        result = gc_planner.run_scheduled_gc(retention_days=30)

        assert result["gc_plan_id"] == run.id
        assert result["rows"] == 0
        db_session.refresh(run)
        assert run.state == GcRunState.PREVIEW
        assert db_session.get(Model, candidate.id) is not None

    @pytest.mark.parametrize("finalize_fails", [False, True])
    def test_hourly_scheduler_finalizes_only_expired_quarantine(
        self,
        db_session: Session,
        monkeypatch: pytest.MonkeyPatch,
        finalize_fails: bool,
    ) -> None:
        run = gc_planner.create_plan(db_session, retention_days=30, requested_by=None)
        run.state = GcRunState.QUARANTINED
        run.quarantine_until = utcnow() - timedelta(seconds=1)
        db_session.add(run)
        db_session.commit()
        monkeypatch.setattr(
            gc_planner, "get_session_factory", lambda: _Factory(db_session)
        )

        if finalize_fails:

            def finalize(*_args, **_kwargs):
                raise gc_planner.GcSafetyError("blocked")
        else:

            def finalize(*_args, **_kwargs):
                run.state = GcRunState.COMPLETED
                return run

        monkeypatch.setattr(gc_planner, "finalize_plan", finalize)

        result = gc_planner.run_scheduled_gc(retention_days=30)

        assert result["gc_plan_id"] == run.id
        assert result["rows"] == (0 if finalize_fails else run.resource_count)


class TestOpenDalS3Witness:
    def _source(self, session, monkeypatch):
        from app.modules.backups import backup_destination
        from tests.factories import build_owned_storage_object

        target = s3_target(endpoint="https://offsite.example.test", bucket="backups")
        declaration = build_failure_domain_declaration(session, target)
        row = build_owned_storage_object(
            session,
            backend="s3_self_hosted",
            namespace="backups",
            key="backups/archive.tar.gz",
            object_kind="backup",
            provider_ref="e" * 64,
            sha256="b" * 64,
            token="publication-token",
        )
        meta = backup_contracts.BackupMeta(
            id="archive",
            created_at=utcnow().isoformat(),
            size_bytes=3,
            storage_backend="local",
            file_count=1,
            app_version="0.13.0",
            path=row.key,
            location="opendal:s3",
            archive_sha256=row.sha256,
            provider_ref=row.provider_ref,
            source_ref=backup_targets.source_reference(
                location="opendal:s3",
                namespace=row.namespace,
                path=row.key,
                provider_ref=row.provider_ref,
            ),
            namespace=row.namespace,
        )
        destination = SimpleNamespace(backend=SimpleNamespace(storage_target=target))
        monkeypatch.setattr(
            backup_destination, "destination_for_ownership", lambda _: destination
        )
        monkeypatch.setattr(backup_catalogue, "list_backup_sources", lambda: [meta])
        verification = backup_contracts.BackupVerification(
            "archive", True, True, "3", 1, []
        )
        calls = []

        def verify(backup_id, *, source_ref):
            calls.append((backup_id, source_ref))
            return verification

        monkeypatch.setattr(backup_verification, "verify_backup", verify)
        return row, meta, declaration, destination, verification, calls

    def test_independent_opendal_s3_archive_can_witness_gc(
        self, db_session, monkeypatch
    ):
        _, meta, _, _, _, calls = self._source(db_session, monkeypatch)

        witness = gc_planner.find_backup_witness()

        assert witness is not None
        assert witness.source_ref == meta.source_ref
        assert witness.archive_sha256 == meta.archive_sha256
        assert witness.backup_identity_evidence["target"]["container"] == "backups"
        assert calls == [(meta.id, meta.source_ref)]

    @pytest.mark.parametrize(
        "mutation",
        [
            "domain",
            "target",
            "digest",
            "token",
            "destination",
            "uncommitted",
            "missing-row",
            "missing-digest",
            "missing-target",
            "wrong-transport",
            "source",
            "transport",
        ],
    )
    def test_unprovable_opendal_source_never_authorizes_gc(
        self, db_session, monkeypatch, mutation
    ):
        from app.db.models import StorageObjectState
        from app.modules.backups import backup_destination

        row, meta, declaration, destination, _, calls = self._source(
            db_session, monkeypatch
        )
        if mutation == "domain":
            db_session.delete(declaration)
        elif mutation == "target":
            destination.backend.storage_target = s3_target(
                endpoint="http://localhost:9000", bucket="backups"
            )
        elif mutation == "digest":
            row.sha256 = "c" * 64
        elif mutation == "token":
            row.token = None
        elif mutation == "missing-row":
            meta.path = "missing.tar.gz"
            meta.source_ref = backup_targets.source_reference(
                location=meta.location,
                namespace=meta.namespace,
                path=meta.path,
                provider_ref=meta.provider_ref,
            )
        elif mutation == "missing-digest":
            row.sha256 = None
        elif mutation == "missing-target":
            destination.backend.storage_target = None
        elif mutation == "wrong-transport":
            destination.backend.storage_target = (
                destination.backend.storage_target.model_copy(
                    update={"transport": "webdav"}
                )
            )
        elif mutation == "destination":
            monkeypatch.setattr(
                backup_destination, "destination_for_ownership", lambda _: None
            )
        elif mutation == "uncommitted":
            row.state = StorageObjectState.PENDING
        elif mutation == "source":
            meta.source_ref = "different-source"
        else:
            meta.location = "opendal:webdav"
        db_session.add(row)
        db_session.commit()

        assert gc_planner.find_backup_witness() is None
        assert calls == []

    @pytest.mark.parametrize(
        "mutation", ["domain", "target", "archive", "invalid", "compatibility"]
    )
    def test_changed_opendal_witness_preserves_quarantined_candidates(
        self, db_session, monkeypatch, mutation
    ):
        _, meta, declaration, destination, verification, _ = self._source(
            db_session, monkeypatch
        )
        admin = build_user(db_session, "opendal-gc-admin", superuser=True)
        candidate = _expired_model(db_session, "opendal-gc-candidate")
        run = gc_planner.create_plan(
            db_session, retention_days=30, requested_by=admin.id
        )
        gc_planner.approve_plan(db_session, run.id, run.digest, admin.id)
        run.quarantine_until = utcnow() - timedelta(seconds=1)
        if mutation == "domain":
            declaration.failure_domain = "changed-domain"
            db_session.add(declaration)
        elif mutation == "target":
            destination.backend.storage_target = s3_target(
                endpoint="https://changed.example.test", bucket="backups"
            )
        elif mutation == "archive":
            meta.archive_sha256 = "c" * 64
        elif mutation == "invalid":
            verification.valid = False
        else:
            verification.app_compatible = False
        db_session.add(run)
        db_session.commit()

        with pytest.raises(gc_planner.GcSafetyError):
            gc_planner.finalize_plan(db_session, run.id)

        db_session.expire_all()
        assert db_session.get(Model, candidate.id) is not None
        assert db_session.get(GcRun, run.id).state == GcRunState.BLOCKED

    @pytest.mark.parametrize("invalid", ["content", "compatibility"])
    def test_failed_opendal_verification_cannot_witness_gc(
        self, db_session, monkeypatch, invalid
    ):
        _, _, _, _, verification, calls = self._source(db_session, monkeypatch)
        if invalid == "content":
            verification.valid = False
        else:
            verification.app_compatible = False
        assert gc_planner.find_backup_witness() is None
        assert len(calls) == 1

    def test_evidence_changed_during_opendal_verification_is_rejected(
        self, db_session, monkeypatch
    ):
        _, _, declaration, _, verification, _ = self._source(db_session, monkeypatch)

        def verify(*_args, **_kwargs):
            declaration.revision = "c" * 32
            db_session.add(declaration)
            db_session.commit()
            return verification

        monkeypatch.setattr(backup_verification, "verify_backup", verify)
        assert gc_planner.find_backup_witness() is None


class TestPrinterGcPlan:
    def test_expired_printer_enters_preview(self, db_session, make_printer):
        from sqlmodel import select

        from app.db.models import GcItem, Printer

        printer = make_printer(trashed=utcnow() - timedelta(days=60))
        result = gc_planner.run_scheduled_gc(retention_days=30)
        assert result["gc_candidates"] == 1
        assert db_session.exec(select(GcItem)).one().resource_kind == "printer"
        assert db_session.get(Printer, printer.id) is not None

    @pytest.mark.parametrize("age", [None, 1], ids=["live", "within-retention"])
    def test_ineligible_printer_stays_out_of_preview(
        self, db_session, make_printer, age
    ):
        printer = make_printer(
            trashed=False if age is None else utcnow() - timedelta(days=age)
        )
        result = gc_planner.run_scheduled_gc(retention_days=30)
        assert result["gc_candidates"] == 0
        assert db_session.get(type(printer), printer.id) is not None

    def test_finalizes_approved_printer_after_quarantine(
        self, db_session, make_printer, make_user, grant_printer_role, monkeypatch
    ):
        from app.db.models import Printer

        printer = make_printer(trashed=utcnow() - timedelta(days=60))
        printer_id = printer.id
        admin = make_user(superuser=True)
        grant_printer_role(admin, printer)
        run = gc_planner.create_plan(
            db_session, retention_days=30, requested_by=admin.id
        )
        monkeypatch.setattr(gc_planner, "find_backup_witness", _witness)
        gc_planner.approve_plan(db_session, run.id, run.digest, admin.id)
        run.quarantine_until = utcnow() - timedelta(seconds=1)
        db_session.add(run)
        db_session.commit()
        monkeypatch.setattr(gc_planner, "_reverify_backup", lambda _run: None)
        finalized = gc_planner.finalize_plan(db_session, run.id)
        assert finalized.state is GcRunState.COMPLETED
        assert db_session.get(Printer, printer_id) is None

    def test_restored_printer_invalidates_preview(
        self, db_session, make_printer, make_user, monkeypatch
    ):
        printer = make_printer(trashed=utcnow() - timedelta(days=60))
        admin = make_user(superuser=True)
        run = gc_planner.create_plan(
            db_session, retention_days=30, requested_by=admin.id
        )
        printer.deleted_at = None
        db_session.add(printer)
        db_session.commit()
        monkeypatch.setattr(gc_planner, "find_backup_witness", _witness)
        with pytest.raises(gc_planner.GcSafetyError, match="gc_candidate_changed"):
            gc_planner.approve_plan(db_session, run.id, run.digest, admin.id)
        assert db_session.get(type(printer), printer.id) is not None


class TestMultipartGcPlan:
    def test_expired_multipart_model_enters_preview(
        self, db_session, make_multipart_model
    ):
        from sqlmodel import select

        from app.db.models import GcItem, MultipartModel

        multipart_model = make_multipart_model(trashed=utcnow() - timedelta(days=60))
        result = gc_planner.run_scheduled_gc(retention_days=30)
        assert result["gc_candidates"] == 1
        assert db_session.exec(select(GcItem)).one().resource_kind == "multipart_model"
        assert db_session.get(MultipartModel, multipart_model.id) is not None

    @pytest.mark.parametrize("age", [None, 1], ids=["live", "within-retention"])
    def test_ineligible_multipart_model_stays_out_of_preview(
        self, db_session, make_multipart_model, age
    ):
        multipart_model = make_multipart_model(
            trashed=False if age is None else utcnow() - timedelta(days=age)
        )
        result = gc_planner.run_scheduled_gc(retention_days=30)
        assert result["gc_candidates"] == 0
        assert db_session.get(type(multipart_model), multipart_model.id) is not None

    def test_finalizes_approved_multipart_model_after_quarantine(
        self, db_session, make_multipart_model, make_user, monkeypatch
    ):
        from app.db.models import MultipartModel

        multipart_model = make_multipart_model(trashed=utcnow() - timedelta(days=60))
        multipart_model_id = multipart_model.id
        admin = make_user(superuser=True)
        run = gc_planner.create_plan(
            db_session, retention_days=30, requested_by=admin.id
        )
        monkeypatch.setattr(gc_planner, "find_backup_witness", _witness)
        gc_planner.approve_plan(db_session, run.id, run.digest, admin.id)
        run.quarantine_until = utcnow() - timedelta(seconds=1)
        db_session.add(run)
        db_session.commit()
        monkeypatch.setattr(gc_planner, "_reverify_backup", lambda _run: None)
        finalized = gc_planner.finalize_plan(db_session, run.id)
        assert finalized.state is GcRunState.COMPLETED
        assert db_session.get(MultipartModel, multipart_model_id) is None

    def test_restored_multipart_model_invalidates_preview(
        self, db_session, make_multipart_model, make_user, monkeypatch
    ):
        multipart_model = make_multipart_model(trashed=utcnow() - timedelta(days=60))
        admin = make_user(superuser=True)
        run = gc_planner.create_plan(
            db_session, retention_days=30, requested_by=admin.id
        )
        multipart_model.deleted_at = None
        db_session.add(multipart_model)
        db_session.commit()
        monkeypatch.setattr(gc_planner, "find_backup_witness", _witness)
        with pytest.raises(gc_planner.GcSafetyError, match="gc_candidate_changed"):
            gc_planner.approve_plan(db_session, run.id, run.digest, admin.id)
        assert db_session.get(type(multipart_model), multipart_model.id) is not None


class TestScheduledGcPublicationRecovery:
    @pytest.mark.parametrize(
        "retention_days", [30, -1], ids=["expiry-enabled", "expiry-disabled"]
    )
    def test_retires_stale_absent_publication(
        self, db_session, local_storage, make_owned_storage_object, retention_days
    ):
        from app.db.models import StorageObjectState
        from app.modules.storage.storage_backend.runtime import get_backend
        from app.modules.storage.storage_ownership import prepare_bytes

        backend = get_backend()
        key = backend.thumbnail_key(905)
        row = make_owned_storage_object(
            backend=backend.backend_name,
            namespace=backend.namespace_for(key),
            key=key,
            object_kind="thumbnail",
            state=StorageObjectState.PENDING,
            token=None,
            created_at=utcnow() - timedelta(days=3),
        )
        gc_planner.run_scheduled_gc(retention_days=retention_days)
        db_session.refresh(row)
        assert row.state is StorageObjectState.RETIRING
        retry = prepare_bytes(
            db_session, backend, key, b"thumbnail", object_kind="thumbnail"
        )
        assert backend.read_bytes(retry.receipt.key) == b"thumbnail"

    def test_preserves_fresh_publication(
        self, db_session, local_storage, make_owned_storage_object
    ):
        from app.db.models import StorageObjectState
        from app.modules.storage.storage_backend.runtime import get_backend

        backend = get_backend()
        row = make_owned_storage_object(
            backend=backend.backend_name,
            namespace=backend.namespace_for(backend.thumbnail_key(906)),
            key=backend.thumbnail_key(906),
            object_kind="thumbnail",
            state=StorageObjectState.PENDING,
            token=None,
        )
        gc_planner.run_scheduled_gc()
        db_session.refresh(row)
        assert row.state is StorageObjectState.PENDING

    def test_preserves_reservations_during_restore(
        self, db_session, local_storage, make_owned_storage_object, monkeypatch
    ):
        from app.db.models import StorageObjectState
        from app.modules.storage.storage_backend.runtime import get_backend

        backend = get_backend()
        row = make_owned_storage_object(
            backend=backend.backend_name,
            namespace=backend.namespace_for(backend.thumbnail_key(907)),
            key=backend.thumbnail_key(907),
            object_kind="thumbnail",
            state=StorageObjectState.PENDING,
            token=None,
            created_at=utcnow() - timedelta(days=3),
        )
        monkeypatch.setattr(backup_maintenance, "restore_in_progress", lambda: True)
        gc_planner.run_scheduled_gc()
        db_session.refresh(row)
        assert row.state is StorageObjectState.PENDING

    def test_recovers_publications_while_preview_waits(
        self, db_session, local_storage, make_owned_storage_object, make_model
    ):
        from app.db.models import StorageObjectState
        from app.modules.storage.storage_backend.runtime import get_backend

        backend = get_backend()
        make_model(trashed=utcnow() - timedelta(days=60))
        preview = gc_planner.create_plan(
            db_session, retention_days=30, requested_by=None, scheduled=True
        )
        row = make_owned_storage_object(
            backend=backend.backend_name,
            namespace=backend.namespace_for(backend.thumbnail_key(908)),
            key=backend.thumbnail_key(908),
            object_kind="thumbnail",
            state=StorageObjectState.PENDING,
            token=None,
            created_at=utcnow() - timedelta(days=3),
        )
        gc_planner.run_scheduled_gc()
        db_session.refresh(row)
        db_session.refresh(preview)
        assert row.state is StorageObjectState.RETIRING
        assert preview.state is GcRunState.PREVIEW


class TestModelGcPlan:
    def test_model_gc_candidate_includes_document_storage_once(
        self, db_session, make_model, make_document
    ):
        expired = utcnow() - timedelta(days=31)
        model = make_model(trashed=expired)
        make_document(
            model_id=model.id,
            kind=DocumentKind.PDF,
            size_bytes=123,
            deleted_at=expired,
        )

        run = gc_planner.create_plan(db_session, retention_days=30, requested_by=None)

        assert run.candidate_pool_count == 1
        assert [
            (item.resource_kind, item.resource_id, item.key_count, item.size_bytes)
            for item in gc_planner._items(db_session, run.id)
        ] == [("model", model.id, 1, 123)]
