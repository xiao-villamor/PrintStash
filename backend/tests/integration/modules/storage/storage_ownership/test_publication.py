"""Storage publication integration tests.

These tests defend reservation-before-publication, durable failure intents, and
the transaction boundary that joins ownership to the caller's domain write.
"""

from __future__ import annotations

import hashlib
from io import BytesIO

import pytest
from sqlalchemy import event, update
from sqlmodel import Session, SQLModel, col, create_engine, select

from app.db.models import (
    FileType,
    OwnedStorageObject,
    StorageDeleteIntent,
    StorageObjectState,
    StoragePublicationLocator,
    User,
)
from app.db.session import _set_sqlite_pragmas, get_session_factory
from app.modules.ingestion.ingestion import _resolve_committed_artifact
from app.modules.storage.storage_backend.contracts import (
    StagedRemoteObject,
    StorageCollisionError,
)
from app.modules.storage.storage_backend.local import LocalStorageBackend
from app.modules.storage.storage_backend.runtime import get_backend
from app.modules.storage.storage_ownership import (
    adopt_publication,
    complete_publication,
    finish_publication_batch,
    prepare_bytes,
    publish_bytes,
    publish_file,
    publish_stream,
    record_creation,
    reserve_creation,
)
from app.modules.storage.storage_publication import lock_publication_locator
from tests._statements import StatementLog
from tests.factories import build_file, build_model, build_user
from tests.factories.storage import (
    build_owned_storage_object,
    build_storage_history_at_scale,
)
from tests.fakes.sqlite_work import sqlite_work


class _FailingLocalStorageBackend(LocalStorageBackend):
    def create_stream(self, src: BytesIO, key: str):
        del src, key
        raise OSError("disk full")


class TestPublishBytes:
    @pytest.mark.parametrize(
        ("receipts", "revocations"),
        [(2048, 0), (0, 2048)],
        ids=["ownership", "deletion"],
    )
    def test_publication_work_is_bounded_by_the_locator(
        self, db_session: Session, receipts: int, revocations: int
    ):
        backend = get_backend()

        def publish(file_id: int):
            key = backend.thumbnail_key(file_id)
            with StatementLog().recording() as sql, sqlite_work(db_session) as work:
                publication = prepare_bytes(
                    db_session, backend, key, b"thumb", object_kind="thumbnail"
                )
                owned = adopt_publication(db_session, publication)
                db_session.commit()
            assert owned.state is StorageObjectState.COMMITTED
            assert (owned.key, owned.token) == (key, publication.receipt.token)
            assert backend.read_bytes(key) == b"thumb"
            return work.instructions, sql.count, sql.max_bound_parameters

        empty, count, bound = publish(3000)
        build_storage_history_at_scale(
            db_session, backend, receipts=receipts, revocations=revocations
        )
        populated, after_count, after_bound = publish(3001)

        assert (after_count, after_bound) == (count, bound)
        assert populated <= empty + 1000

    def test_fresh_session_resolves_a_committed_artifact_after_ack_failure(
        self, db_session: Session
    ) -> None:
        backend = get_backend()
        model = build_model(db_session, "Ack proof")
        assert model.id is not None
        key = backend.blob_key("commit-proof", 1, "part.stl")
        payload = b"committed-after-ack-loss"
        receipt = backend.create_bytes(payload, key)
        record_creation(
            db_session,
            receipt,
            object_kind="artifact",
            sha256=hashlib.sha256(payload).hexdigest(),
        )
        build_file(
            db_session,
            model,
            path=key,
            filename="part.stl",
            file_type=FileType.STL,
            version=1,
            size_bytes=len(payload),
            sha256=hashlib.sha256(payload).hexdigest(),
        )
        db_session.commit()

        resolved = _resolve_committed_artifact(
            backend=backend,
            key=key,
            model_id=model.id,
            blob_hash=hashlib.sha256(payload).hexdigest(),
            ingestion_key=None,
        )

        assert resolved is not None
        assert resolved.path == key

    @pytest.mark.parametrize(
        ("object_kind", "key_method", "arguments"),
        [
            ("artifact", "blob_key", ("managed", 1, "part.stl")),
            ("thumbnail", "thumbnail_key", (701,)),
            ("model_source_cover", "source_cover_key", (702,)),
            ("capture_upload_slot", "capture_upload_slot_key", ("slot-703",)),
            ("derived_stl_cache", "stl_cache_key", ("a" * 64,)),
            ("collection_image", "collection_image_key", (704, "image.png")),
            ("document_file", "document_file_key", (705, "manual.pdf")),
            ("document_image", "document_image_key", (706, "image.png")),
            ("print_photo", "print_photo_key", (708, "photo.jpg")),
            ("revision_project", "revision_project_key", (709, "plate.3mf")),
            (
                "multipart_model_cover",
                "multipart_model_cover_key",
                (707, "cover.webp"),
            ),
        ],
    )
    def test_publishes_every_managed_key_kind_through_the_ledger(
        self,
        db_session: Session,
        object_kind: str,
        key_method: str,
        arguments: tuple[object, ...],
    ) -> None:
        backend = get_backend()
        key = getattr(backend, key_method)(*arguments)

        publish_bytes(db_session, backend, key, b"managed", object_kind=object_kind)
        db_session.commit()

        row = db_session.exec(
            select(OwnedStorageObject).where(OwnedStorageObject.key == key)
        ).one()
        assert row.object_kind == object_kind
        assert row.state is StorageObjectState.COMMITTED

    def test_reserves_the_key_durably_before_storage_publication(
        self, db_session: Session
    ) -> None:
        backend = get_backend()
        key = backend.thumbnail_key(900)

        reservation_id = reserve_creation(
            db_session,
            backend,
            key,
            object_kind="thumbnail",
            expected_size=5,
        )

        with get_session_factory().session() as independent:
            row = independent.get(OwnedStorageObject, reservation_id.id)
            assert row is not None
            assert row.state is StorageObjectState.PENDING
        assert not backend.exists(key)

    def test_rejects_a_duplicate_pending_reservation(self, db_session: Session) -> None:
        backend = get_backend()
        key = backend.thumbnail_key(899)
        first_id = reserve_creation(db_session, backend, key, object_kind="thumbnail")

        with pytest.raises(StorageCollisionError):
            reserve_creation(db_session, backend, key, object_kind="thumbnail")

        with get_session_factory().session() as independent:
            assert independent.get(OwnedStorageObject, first_id.id) is not None

    def test_commits_ownership_with_the_callers_transaction(
        self, db_session: Session
    ) -> None:
        backend = get_backend()
        key = backend.thumbnail_key(901)

        publish_bytes(db_session, backend, key, b"thumbnail", object_kind="thumbnail")
        db_session.commit()

        row = db_session.exec(
            select(OwnedStorageObject).where(OwnedStorageObject.key == key)
        ).one()
        assert row.state is StorageObjectState.COMMITTED

    def test_leaves_pending_intent_when_storage_fails(
        self, db_session: Session
    ) -> None:
        backend = _FailingLocalStorageBackend()
        key = backend.thumbnail_key(902)

        with pytest.raises(OSError, match="disk full"):
            publish_bytes(
                db_session, backend, key, b"thumbnail", object_kind="thumbnail"
            )

        with get_session_factory().session() as independent:
            row = independent.exec(
                select(OwnedStorageObject).where(OwnedStorageObject.key == key)
            ).one()
            assert row.state is StorageObjectState.PENDING
            assert row.last_error == "OSError"

    def test_keeps_pending_intent_when_the_domain_transaction_rolls_back(
        self, db_session: Session
    ) -> None:
        backend = get_backend()
        key = backend.thumbnail_key(903)

        publish_bytes(db_session, backend, key, b"thumbnail", object_kind="thumbnail")
        db_session.rollback()

        with get_session_factory().session() as independent:
            row = independent.exec(
                select(OwnedStorageObject).where(OwnedStorageObject.key == key)
            ).one()
            assert row.state is StorageObjectState.PENDING

    def test_flushed_caller_dml_rolls_back_after_publication(self, tmp_path) -> None:
        engine = create_engine(
            f"sqlite:///{tmp_path / 'publication-atomicity.sqlite'}",
            connect_args={"check_same_thread": False},
        )
        event.listen(engine, "connect", _set_sqlite_pragmas)
        SQLModel.metadata.create_all(engine)
        backend = get_backend()
        key = backend.thumbnail_key(904)

        with Session(engine) as caller:
            user = build_user(caller, "rolled-back-before-publication")
            user.email = "must-rollback@example.test"
            caller.add(user)
            caller.flush()

            with pytest.raises(
                RuntimeError,
                match="storage_publication_requires_clean_sqlite_transaction",
            ):
                publish_bytes(
                    caller, backend, key, b"thumbnail", object_kind="thumbnail"
                )
            caller.rollback()

        with Session(engine) as independent:
            persisted = independent.exec(
                select(User).where(User.username == "rolled-back-before-publication")
            ).one()
            assert persisted.email is None
        engine.dispose()


class TestPublishStream:
    def test_publishes_stream_content_with_supplied_hash(
        self, db_session: Session
    ) -> None:
        backend = get_backend()
        key = backend.thumbnail_key(920)
        digest = hashlib.sha256(b"streamed").hexdigest()

        receipt = publish_stream(
            db_session,
            backend,
            key,
            BytesIO(b"streamed"),
            object_kind="thumbnail",
            expected_size=8,
            sha256=digest,
        )
        db_session.commit()

        assert backend.read_bytes(key) == b"streamed"
        row = db_session.exec(
            select(OwnedStorageObject).where(OwnedStorageObject.key == key)
        ).one()
        assert receipt.size == 8
        assert row.state is StorageObjectState.COMMITTED
        assert row.sha256 == digest

    def test_leaves_a_pending_intent_when_stream_publication_fails(
        self, db_session: Session
    ) -> None:
        backend = _FailingLocalStorageBackend()
        key = backend.thumbnail_key(921)

        with pytest.raises(OSError, match="disk full"):
            publish_stream(
                db_session,
                backend,
                key,
                BytesIO(b"streamed"),
                object_kind="thumbnail",
            )

        row = db_session.exec(
            select(OwnedStorageObject).where(OwnedStorageObject.key == key)
        ).one()
        assert row.state is StorageObjectState.PENDING
        assert row.last_error == "OSError"


class TestPublishFile:
    def test_publishes_a_staged_file_without_removing_the_source(
        self, db_session: Session, tmp_path
    ) -> None:
        backend = get_backend()
        source = tmp_path / "staged.stl"
        source.write_bytes(b"staged")
        key = backend.thumbnail_key(922)

        receipt = publish_file(
            db_session, backend, key, source, object_kind="thumbnail"
        )
        db_session.commit()

        assert source.exists()
        assert backend.read_bytes(key) == b"staged"
        assert receipt.size == 6

    def test_moves_a_staged_file_into_storage_when_requested(
        self, db_session: Session, tmp_path
    ) -> None:
        backend = get_backend()
        source = tmp_path / "staged.stl"
        source.write_bytes(b"staged")
        key = backend.thumbnail_key(923)

        publish_file(
            db_session, backend, key, source, object_kind="thumbnail", move=True
        )
        db_session.commit()

        assert not source.exists()
        assert backend.read_bytes(key) == b"staged"

    def test_publishes_the_local_copy_when_the_store_cannot_copy_server_side(
        self, db_session: Session, tmp_path
    ) -> None:
        # Local storage never copies server-side; an offered remote source
        # must not cost the local publication anything.
        backend = get_backend()
        source = tmp_path / "staged.stl"
        source.write_bytes(b"staged")
        key = backend.thumbnail_key(926)
        elsewhere = StagedRemoteObject(
            key="vault-data/staging/artifact-uploads/session",
            size=6,
            namespace="vault/vault-data/",
            provider_ref=None,
            etag='"etag"',
        )

        publish_file(
            db_session,
            backend,
            key,
            source,
            object_kind="thumbnail",
            move=True,
            remote_source=elsewhere,
        )
        db_session.commit()

        assert backend.read_bytes(key) == b"staged"

    def test_can_bind_a_staged_file_to_a_purpose_scoped_provider(
        self, db_session: Session, tmp_path
    ) -> None:
        backend = get_backend()
        source = tmp_path / "backup.tar.gz"
        source.write_bytes(b"backup")
        key = backend.thumbnail_key(925)
        scoped_ref = "a" * 64

        receipt = publish_file(
            db_session,
            backend,
            key,
            source,
            object_kind="backup",
            provider_ref=scoped_ref,
        )
        db_session.commit()

        row = db_session.exec(
            select(OwnedStorageObject).where(OwnedStorageObject.key == key)
        ).one()
        assert receipt.provider_ref == scoped_ref
        assert row.provider_ref == scoped_ref

    def test_leaves_a_pending_intent_when_staged_file_publication_fails(
        self, db_session: Session, tmp_path
    ) -> None:
        backend = _FailingLocalStorageBackend()
        source = tmp_path / "staged.stl"
        source.write_bytes(b"staged")
        key = backend.thumbnail_key(924)

        with pytest.raises(OSError, match="disk full"):
            publish_file(db_session, backend, key, source, object_kind="thumbnail")

        row = db_session.exec(
            select(OwnedStorageObject).where(OwnedStorageObject.key == key)
        ).one()
        assert row.state is StorageObjectState.PENDING
        assert row.last_error == "OSError"
        assert not backend.exists(key)


class TestReserveCreation:
    def test_reserves_a_fresh_publication_with_one_locator_lock(
        self, db_session, sql_statements
    ):
        backend = get_backend()
        key = backend.thumbnail_key(910)
        with sql_statements.recording():
            reservation = reserve_creation(
                db_session,
                backend,
                key,
                object_kind="thumbnail",
                expected_size=4,
                sha256=hashlib.sha256(b"data").hexdigest(),
            )

        locks = [
            statement.sql
            for statement in sql_statements.statements
            if statement.sql.startswith("INSERT INTO storage_publication_locators")
        ]
        with Session(db_session.get_bind()) as reader:
            row = reader.get(OwnedStorageObject, reservation.id)
            assert row is not None
            assert row.state is StorageObjectState.PENDING
            assert row.size_bytes == 4
        assert len(locks) == 1
        lookups = [
            statement
            for statement in sql_statements.statements
            if "FROM owned_storage_objects" in statement.sql
        ]
        assert len(lookups) == 1

    def test_rejects_a_replacement_observed_during_the_absence_check(
        self,
        db_session: Session,
        make_owned_storage_object,
        monkeypatch: pytest.MonkeyPatch,
    ):
        backend = get_backend()
        key = backend.thumbnail_key(911)
        namespace = backend.namespace_for(key)
        old = make_owned_storage_object(key=key, namespace=namespace)
        old_id = old.id
        assert old_id is not None
        old_generation = old.publication_generation
        db_session.commit()

        def replace_before_returning_absent(probed_key: str) -> bool:
            assert probed_key == key
            # The storage call must run after releasing the SQL writer.
            with Session(db_session.get_bind()) as concurrent:
                previous = concurrent.get(OwnedStorageObject, old_id)
                assert previous is not None
                previous.state = StorageObjectState.RETIRING
                concurrent.flush()
                build_owned_storage_object(
                    concurrent, key=key, namespace=namespace, token="replacement"
                )
                concurrent.commit()
            return False

        monkeypatch.setattr(backend, "exists", replace_before_returning_absent)
        with pytest.raises(StorageCollisionError):
            reserve_creation(db_session, backend, key, object_kind="thumbnail")
        with Session(db_session.get_bind()) as reader:
            active = reader.exec(
                select(OwnedStorageObject).where(
                    OwnedStorageObject.key == key,
                    OwnedStorageObject.state != StorageObjectState.RETIRING,
                )
            ).one()
            assert active.id != old_id
            assert active.publication_generation != old_generation
            assert active.token == "replacement"
            assert active.state is StorageObjectState.COMMITTED

    def test_refuses_namespace_drift_during_an_absence_probe(
        self,
        db_session: Session,
        make_owned_storage_object,
        monkeypatch: pytest.MonkeyPatch,
    ):
        backend = get_backend()
        key = backend.thumbnail_key(914)
        namespace = backend.namespace_for(key)
        old = make_owned_storage_object(key=key, namespace=namespace)
        generation = old.publication_generation
        db_session.commit()

        def move_root(probed_key: str) -> bool:
            assert probed_key == key
            monkeypatch.setattr(backend, "namespace_for", lambda _key: "different-root")
            return False

        monkeypatch.setattr(backend, "exists", move_root)
        with pytest.raises(StorageCollisionError):
            reserve_creation(db_session, backend, key, object_kind="thumbnail")
        with Session(db_session.get_bind()) as reader:
            proof = reader.exec(
                select(OwnedStorageObject).where(OwnedStorageObject.key == key)
            ).one()
            assert proof.state is StorageObjectState.COMMITTED
            assert proof.publication_generation == generation
            assert proof.namespace == namespace

    def test_adopts_a_single_original_with_one_locator_lock(
        self, db_session, sql_statements
    ):
        backend = get_backend()
        key = backend.blob_key("publication", 1, "single.stl")
        candidate = prepare_bytes(
            db_session, backend, key, b"source", object_kind="artifact"
        )
        with sql_statements.recording():
            finish_publication_batch(
                db_session, publications=(candidate,), retirements=()
            )
            db_session.commit()

        locks = [
            record
            for record in sql_statements.statements
            if record.sql.startswith("INSERT INTO storage_publication_locators")
        ]
        assert len(locks) == 1
        with Session(db_session.get_bind()) as reader:
            proof = reader.get(OwnedStorageObject, candidate.reservation.id)
            assert proof is not None
            assert proof.state is StorageObjectState.COMMITTED
            assert proof.token == candidate.receipt.token
        assert backend.read_bytes(key) == b"source"

    def test_rejects_a_corrupt_publication_anchor_on_a_repeated_lock(self, db_session):
        backend = get_backend()
        key = backend.thumbnail_key(912)
        locator = {
            "backend": backend.backend_name,
            "namespace": backend.namespace_for(key),
            "key": key,
        }
        lock_publication_locator(db_session, **locator)
        anchor = db_session.exec(
            select(StoragePublicationLocator).where(
                StoragePublicationLocator.key == key
            )
        ).one()
        db_session.connection().execute(
            update(StoragePublicationLocator)
            .where(col(StoragePublicationLocator.id) == anchor.id)
            .values(namespace="other-root")
        )
        assert anchor.namespace == locator["namespace"]
        with pytest.raises(
            RuntimeError, match="storage_publication_locator_identity_corrupt"
        ):
            lock_publication_locator(db_session, **locator)
        db_session.rollback()

    def test_keeps_the_legacy_provider_check_on_an_explicit_destination(
        self, db_session
    ):
        backend = get_backend()
        key = backend.thumbnail_key(913)
        receipt = publish_bytes(
            db_session, backend, key, b"existing", object_kind="thumbnail"
        )
        db_session.commit()
        with pytest.raises(StorageCollisionError):
            reserve_creation(
                db_session, backend, key, object_kind="thumbnail", provider_ref="other"
            )
        proof = db_session.exec(
            select(OwnedStorageObject)
            .where(OwnedStorageObject.key == key)
            .execution_options(populate_existing=True)
        ).one()
        assert proof.state is StorageObjectState.COMMITTED
        assert proof.token == receipt.token
        assert backend.read_bytes(key) == b"existing"

    def test_reuses_a_stale_committed_locator_when_bytes_are_absent(
        self, db_session: Session, make_owned_storage_object
    ) -> None:
        backend = get_backend()
        key = backend.thumbnail_key(930)
        row = make_owned_storage_object(
            backend=backend.backend_name,
            namespace=backend.namespace_for(key),
            key=key,
            object_kind="thumbnail",
            state=StorageObjectState.COMMITTED,
            token="old-token",
            size_bytes=5,
            etag="old-etag",
        )
        db_session.add(row)
        db_session.commit()
        original_id = row.id

        reservation_id = reserve_creation(
            db_session,
            backend,
            key,
            object_kind="thumbnail",
            expected_size=8,
            sha256="new-hash",
        )

        db_session.refresh(row)
        assert reservation_id.id != original_id
        assert row.state is StorageObjectState.RETIRING
        assert row.token == "old-token"
        assert row.size_bytes == 5
        fresh = db_session.get(OwnedStorageObject, reservation_id.id)
        assert fresh is not None
        assert fresh.publication_generation != row.publication_generation
        assert fresh.state is StorageObjectState.PENDING
        assert fresh.token is None
        assert fresh.size_bytes == 8
        assert fresh.sha256 == "new-hash"

    def test_rejects_completion_when_the_reservation_is_missing(
        self, db_session: Session
    ) -> None:
        backend = get_backend()
        key = backend.thumbnail_key(931)

        reservation = reserve_creation(
            db_session, backend, key, object_kind="thumbnail"
        )
        row = db_session.get(OwnedStorageObject, reservation.id)
        assert row is not None
        db_session.delete(row)
        db_session.commit()
        creation = backend.create_bytes(b"lost", key)

        with pytest.raises(RuntimeError, match="storage_reservation_retired"):
            complete_publication(
                db_session,
                reservation,
                creation,
                object_kind="thumbnail",
                sha256=None,
            )
        db_session.rollback()
        assert db_session.get(OwnedStorageObject, reservation.id) is None
        intent = db_session.exec(select(StorageDeleteIntent)).one()
        assert intent.key == creation.key
        assert intent.token == creation.token
        assert backend.read_bytes(key) == b"lost"
