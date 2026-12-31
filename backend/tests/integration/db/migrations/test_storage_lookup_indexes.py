"""Index round trips preserve active ownership, retired generations and revocations."""

import pytest
from alembic.script.revision import RevisionError
from sqlalchemy import Engine, event, inspect, text
from sqlmodel import Session, create_engine, select

from alembic import command
from app.core.time import utcnow
from app.db.migrate import _alembic_config, run_migrations, schema_is_current
from app.db.models import OwnedStorageObject, StorageDeleteIntent, StorageObjectState
from app.db.url import normalize_database_url
from app.modules.storage.storage_backend.runtime import get_backend
from app.modules.storage.storage_receipts import provider_ref_for_backend
from tests.containers import fresh_postgres_database
from tests.factories.migration_rows import seed_schema_row
from tests.factories.storage import (
    build_owned_storage_object,
    build_storage_delete_intent,
)

_BEFORE = "76f146557fe9"
_MATERIAL_SOURCE = "19ce525a74b8"
_STORAGE_INDEXES = "42223f5020db"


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
        config = _alembic_config(url)
        if upgrade:
            command.upgrade(config, _BEFORE)
        else:
            run_migrations(url)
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


class TestStorageIndexMerge:
    @pytest.mark.parametrize(
        "postgres", [False, pytest.param(True, marks=pytest.mark.postgres)]
    )
    @pytest.mark.parametrize(
        ("installed", "source", "expected"),
        [
            pytest.param(_MATERIAL_SOURCE, "qidi_box", "qidi_box", id="material"),
            pytest.param(_STORAGE_INDEXES, "BAMBU_AMS", "bambu_ams", id="storage"),
        ],
    )
    def test_upgrades_populated_vault_from_either_revision(
        self, tmp_path, postgres, installed, source, expected
    ):
        url = (
            fresh_postgres_database("storage_index_merge")
            if postgres
            else f"sqlite:///{tmp_path / 'installed.db'}"
        )
        config = _alembic_config(url)
        if postgres:
            # The historical baseline is SQLite-only. Start from the last
            # shared revision on PostgreSQL via the supported downgrade path.
            run_migrations(url)
            command.downgrade(config, _BEFORE)
        command.upgrade(config, installed)
        engine = create_engine(normalize_database_url(url))
        try:
            with engine.begin() as connection:
                seed_schema_row(
                    connection,
                    "printers",
                    id=1,
                    name="Workshop",
                    provider="BAMBU_LAN",
                    status="READY",
                )
                seed_schema_row(
                    connection,
                    "printer_material_slots",
                    id=1,
                    printer_id=1,
                    slot_key="slot-1",
                    label="Slot 1",
                    state="LOADED",
                    source=source,
                    spool_id=10,
                )
            with Session(engine) as session:
                build_owned_storage_object(
                    session, key="files/part.stl", committed_at=utcnow()
                )
            history = _history(engine)
            assert len(history[0]) == 1

            run_migrations(url)

            assert schema_is_current(url)
            assert _history(engine) == history
            _check_indexes(engine, upgraded=True)
            with engine.connect() as connection:
                assert connection.execute(
                    text("SELECT source, spool_id FROM printer_material_slots")
                ).one() == (expected, 10)
        finally:
            engine.dispose()

    def test_resumes_with_both_parent_revisions(self, tmp_path):
        url = f"sqlite:///{tmp_path / 'resume.db'}"
        config = _alembic_config(url)
        # Reproduce SQLite's durable state between the second parent upgrade
        # and recording the merge revision.
        command.upgrade(config, _MATERIAL_SOURCE)
        command.upgrade(config, _STORAGE_INDEXES)
        engine = create_engine(url)
        try:
            with engine.connect() as connection:
                revisions = connection.execute(
                    text("SELECT version_num FROM alembic_version")
                ).scalars()
                assert set(revisions) == {_MATERIAL_SOURCE, _STORAGE_INDEXES}

            run_migrations(url)

            assert schema_is_current(url)
            _check_indexes(engine, upgraded=True)
        finally:
            engine.dispose()

    def test_rejects_overlapping_revisions(self, tmp_path):
        url = f"sqlite:///{tmp_path / 'overlap.db'}"
        command.upgrade(_alembic_config(url), _MATERIAL_SOURCE)
        engine = create_engine(url)
        try:
            # A parent and its own ancestor cannot both be branch tips.
            with engine.begin() as connection:
                connection.execute(
                    text("INSERT INTO alembic_version (version_num) VALUES (:version)"),
                    {"version": _BEFORE},
                )

            with pytest.raises(RevisionError, match="overlaps"):
                run_migrations(url)

            with engine.connect() as connection:
                revisions = connection.execute(
                    text("SELECT version_num FROM alembic_version")
                ).scalars()
                assert set(revisions) == {_MATERIAL_SOURCE, _BEFORE}
            _check_indexes(engine, upgraded=False)
        finally:
            engine.dispose()
