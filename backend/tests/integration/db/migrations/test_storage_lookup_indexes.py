"""Index round trips preserve active ownership, retired generations and revocations."""

import pytest
from sqlalchemy import Engine, event, inspect
from sqlmodel import Session, create_engine, select

from alembic import command
from app.core.time import utcnow
from app.db.migrate import _alembic_config, run_migrations
from app.db.models import OwnedStorageObject, StorageDeleteIntent, StorageObjectState
from app.db.url import normalize_database_url
from app.modules.storage.storage_backend.runtime import get_backend
from app.modules.storage.storage_receipts import provider_ref_for_backend
from tests.containers import fresh_postgres_database
from tests.factories.storage import (
    build_owned_storage_object,
    build_storage_delete_intent,
)

_BEFORE = "76f146557fe9"


def _history(engine):
    with Session(engine) as session:
        return [
            [row.model_dump() for row in session.exec(select(table).order_by(table.id))]
            for table in (OwnedStorageObject, StorageDeleteIntent)
        ]


def _check_indexes(engine, *, upgraded):
    for table in ("owned_storage_objects", "storage_delete_intents"):
        indexes = {entry["name"]: entry for entry in inspect(engine).get_indexes(table)}
        assert indexes[f"ix_{table}_backend"]["column_names"] == ["backend"]
        digest = f"ix_{table}_sha256"
        locator = f"ix_{table}_key"
        if upgraded:
            assert indexes[locator]["column_names"] == ["key"]
            if engine.dialect.name == "postgresql":
                assert indexes[locator]["dialect_options"]["postgresql_using"] == "hash"
            assert digest not in indexes
        else:
            assert indexes[digest]["column_names"] == ["sha256"]
            assert locator not in indexes
        if table == "owned_storage_objects":
            assert "uq_owned_storage_active_legacy_locator" in indexes
            assert "uq_owned_storage_active_provider_locator" in indexes
            assert ("ix_owned_storage_objects_committed_at" in indexes) is not upgraded


class TestStorageLookupIndexes:
    @pytest.mark.parametrize(
        "postgres", [False, pytest.param(True, marks=pytest.mark.postgres)]
    )
    def test_index_round_trip_preserves_ledger_history(self, tmp_path, postgres):
        url = (
            fresh_postgres_database("storage_lookup")
            if postgres
            else f"sqlite:///{tmp_path / 'ledger.db'}"
        )
        run_migrations(url)
        config = _alembic_config(url)
        engine = create_engine(normalize_database_url(url))
        try:
            _check_indexes(engine, upgraded=True)
            command.downgrade(config, _BEFORE)
            _check_indexes(engine, upgraded=False)
            backend = get_backend()
            key = backend.thumbnail_key(456)
            receipt = backend.create_bytes(b"thumbnail", key)
            provider = provider_ref_for_backend(backend, namespace=receipt.namespace)
            with Session(engine) as session:
                build_owned_storage_object(
                    session,
                    namespace=receipt.namespace,
                    key=key,
                    object_kind="thumbnail",
                    state=StorageObjectState.RETIRING,
                    committed_at=utcnow(),
                    token=receipt.token,
                    provider_ref=provider,
                    size_bytes=receipt.size,
                    device=receipt.device,
                    inode=receipt.inode,
                    ctime_ns=receipt.ctime_ns,
                )
                # Old retired rows are outside the partial unique indexes.
                # A UTF-8 key can exceed PostgreSQL's btree tuple limit.
                build_owned_storage_object(
                    session,
                    namespace=receipt.namespace,
                    key="".join(chr(0x4E00 + i) for i in range(1200)),
                    state=StorageObjectState.RETIRING,
                    committed_at=utcnow(),
                )
                build_storage_delete_intent(session, backend, receipt)
                build_owned_storage_object(
                    session,
                    namespace=receipt.namespace,
                    key=key,
                    object_kind="thumbnail",
                    state=StorageObjectState.PENDING,
                    token=None,
                    provider_ref=provider,
                )
            expected = _history(engine)
            assert [len(rows) for rows in expected] == [3, 1]
            for upgraded in (True, False, True):
                if upgraded:
                    command.upgrade(config, "head")
                else:
                    command.downgrade(config, _BEFORE)
                _check_indexes(engine, upgraded=upgraded)
                assert _history(engine) == expected
        finally:
            engine.dispose()

    @pytest.mark.parametrize("upgrade", [True, False], ids=["upgrade", "downgrade"])
    def test_interrupted_change_is_atomic(self, tmp_path, upgrade):
        path = tmp_path / "interrupted.db"
        url = f"sqlite:///{path}"
        run_migrations(url)
        config = _alembic_config(url)
        if upgrade:
            command.downgrade(config, _BEFORE)
        engine = create_engine(url)

        def stop_after_index(connection, cursor, statement, params, context, many):
            if (
                connection.engine.url == engine.url
                and statement.lstrip().startswith("CREATE INDEX")
                and "ix_owned_storage_objects_" in statement
            ):
                raise RuntimeError("interrupted during index rebuild")

        def migrate():
            if upgrade:
                command.upgrade(config, "head")
            else:
                command.downgrade(config, _BEFORE)

        try:
            event.listen(Engine, "after_cursor_execute", stop_after_index)
            try:
                with pytest.raises(
                    RuntimeError, match="interrupted during index rebuild"
                ):
                    migrate()
            finally:
                event.remove(Engine, "after_cursor_execute", stop_after_index)
            _check_indexes(engine, upgraded=not upgrade)
            migrate()
            _check_indexes(engine, upgraded=upgrade)
        finally:
            engine.dispose()
