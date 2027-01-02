"""Checking each new G-code path must stay bounded as a mount accumulates history."""

import hashlib

import pytest
from psycopg.errors import LockNotAvailable
from sqlalchemy import create_engine, insert
from sqlalchemy.exc import OperationalError
from sqlmodel import Session, SQLModel

from app.db.models import ExternalLibraryTombstone
from app.db.stored_ids import stored_id
from app.modules.library.source_tombstones import PendingWriteback, reserve_trial_copy
from tests._statements import StatementLog
from tests.containers import fresh_postgres_database
from tests.factories.ops import build_external_library
from tests.fakes.sqlite_work import sqlite_work


class TestReserveTrialCopy:
    def test_a_lookup_skips_unrelated_reservations_in_one_library(
        self, db_session, make_external_library, tmp_path
    ):
        library = make_external_library(tmp_path)
        library_id = library.id

        def lookup():
            with (
                StatementLog().recording() as queries,
                sqlite_work(db_session, exact=True) as work,
            ):
                key = reserve_trial_copy(
                    db_session, library_id, "ordinary.gcode", "f" * 64
                )
            assert key is None
            db_session.rollback()
            return queries.count, queries.max_bound_parameters, work.instructions

        def reserve(start, count):
            db_session.connection().execute(
                insert(ExternalLibraryTombstone),
                [
                    {
                        "library_id": library_id,
                        "source_key": f"generated-{n}.gcode",
                        "reason": "pending_writeback",
                        "sha256": hashlib.sha256(str(n).encode()).hexdigest(),
                    }
                    for n in range(start, start + count)
                ],
            )
            db_session.commit()

        reserve(0, 10)
        before = lookup()
        reserve(10, 2500)

        after = lookup()

        assert after[:2] == before[:2]
        assert after[2] <= before[2] + 500

    @pytest.mark.postgres
    @pytest.mark.parametrize("published", [True, False])
    def test_postgres_serializes_discovery_with_pending_publication(
        self, tmp_path, published
    ):
        engine = create_engine(fresh_postgres_database("trial_discovery"))
        try:
            SQLModel.metadata.create_all(engine)
            with Session(engine) as seed:
                library = stored_id(build_external_library(seed, tmp_path / "mount"))
                other = stored_id(build_external_library(seed, tmp_path / "another"))
            digest = "d" * 64
            with Session(engine) as writer, Session(engine) as scan:
                PendingWriteback(library, "saved.gcode", digest).reserve(writer)
                scan.connection().exec_driver_sql("SET LOCAL lock_timeout = '250ms'")
                assert reserve_trial_copy(scan, other, "other.gcode", digest) is None
                with pytest.raises(OperationalError) as error:
                    reserve_trial_copy(scan, library, "copy.gcode", digest)
                assert isinstance(error.value.orig, LockNotAvailable)
                scan.rollback()

                if published:
                    writer.commit()
                else:
                    writer.rollback()
                key = reserve_trial_copy(scan, library, "copy.gcode", digest)
                assert (key is not None) == published
        finally:
            engine.dispose()
