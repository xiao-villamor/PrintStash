"""Spoolman sync beside other preset writers on PostgreSQL, whose waits hide new rows."""

import asyncio
from collections.abc import Iterator
from concurrent.futures import Future, ThreadPoolExecutor
from threading import Event
from time import monotonic
from unittest.mock import AsyncMock, patch

import pytest
from fastapi import HTTPException
from sqlalchemy import Engine, event, func, text
from sqlmodel import Session, create_engine, select

from app.api.v1.filaments import create_filament_profile
from app.db.migrate import run_migrations
from app.db.models import FilamentProfile
from app.db.url import normalize_database_url
from app.modules.administration import runtime_config
from app.modules.printing import filament_sync
from app.schemas.models import FilamentProfileCreate
from tests.containers import fresh_postgres_database


@pytest.fixture
def pg_presets() -> Iterator[Engine]:
    url = fresh_postgres_database("filament_sync")
    run_migrations(url)
    engine = create_engine(
        normalize_database_url(url), connect_args={"options": "-c lock_timeout=10000"}
    )
    try:
        with Session(engine) as session:
            runtime_config.set_spoolman_config(
                session, base_url="http://spoolman.local"
            )
            runtime_config.set_spoolman_enabled(session, True)
            session.add(FilamentProfile(name="Blue", spoolman_filament_id=1))
            session.commit()
        yield engine
    finally:
        engine.dispose()


def _wait_for_block(engine: Engine, waiting: int, pending: Future) -> None:
    deadline = monotonic() + 10
    interval = Event()
    with engine.connect() as reader:
        while monotonic() < deadline and not pending.done():
            blockers = reader.execute(
                text("SELECT pg_blocking_pids(:waiting)"), {"waiting": waiting}
            ).scalar_one()
            if blockers:
                return
            interval.wait(0.01)
    pytest.fail("it did not wait for the other writer")


class TestConcurrentSync:
    def test_finds_presets_the_other_sync_created(self, pg_presets: Engine):
        inventory = [{"id": 1, "name": "Blue"}, {"id": 2, "name": "Red"}]
        reached, release = Event(), Event()

        def pause(session: Session) -> None:
            reached.set()
            assert release.wait(20)

        with (
            Session(pg_presets) as first,
            Session(pg_presets) as second,
            patch.object(filament_sync, "get_spoolman_client") as client,
            ThreadPoolExecutor(2) as pool,
        ):
            client.return_value.list_filaments = AsyncMock(return_value=inventory)
            waiting = second.exec(select(func.pg_backend_pid())).one()
            event.listen(first, "before_commit", pause)
            try:
                created = pool.submit(
                    asyncio.run, filament_sync.sync_from_spoolman(first)
                )
                assert reached.wait(20)
                refreshed = pool.submit(
                    asyncio.run, filament_sync.sync_from_spoolman(second)
                )
                _wait_for_block(pg_presets, waiting, refreshed)
            finally:
                release.set()
            results = created.result(20).as_dict(), refreshed.result(20).as_dict()

        assert results == (
            {"created": 1, "updated": 1, "adopted": 0, "unlinked": 0},
            {"created": 0, "updated": 2, "adopted": 0, "unlinked": 0},
        )
        with Session(pg_presets) as session:
            names = select(FilamentProfile.spoolman_filament_id, FilamentProfile.name)
            assert dict(session.exec(names).all()) == {1: "Blue", 2: "Red"}

    def test_keeps_a_preset_created_while_it_waits(self, pg_presets: Engine):
        inventory = [{"id": 1, "name": "Blue"}, {"id": 2, "name": "Red"}]
        with (
            Session(pg_presets) as person,
            Session(pg_presets) as syncing,
            patch.object(filament_sync, "get_spoolman_client") as client,
            ThreadPoolExecutor(1) as pool,
        ):
            client.return_value.list_filaments = AsyncMock(return_value=inventory)
            waiting = syncing.exec(select(func.pg_backend_pid())).one()
            person.add(FilamentProfile(name="Red", material_type="PETG"))
            person.flush()
            try:
                pending = pool.submit(
                    asyncio.run, filament_sync.sync_from_spoolman(syncing)
                )
                _wait_for_block(pg_presets, waiting, pending)
            finally:
                person.commit()
            result = pending.result(20)

        assert (result.created, result.updated) == (1, 1)
        with Session(pg_presets) as session:
            presets = select(FilamentProfile.name, FilamentProfile.spoolman_filament_id)
            assert dict(session.exec(presets).all()) == {
                "Blue": 1,
                "Red": None,
                "Red (2)": 2,
            }

    def test_refuses_a_name_the_sync_is_adding(self, pg_presets: Engine):
        inventory = [{"id": 1, "name": "Blue"}, {"id": 2, "name": "Red"}]
        reached, release = Event(), Event()

        def pause(session: Session) -> None:
            reached.set()
            assert release.wait(20)

        with (
            Session(pg_presets) as syncing,
            Session(pg_presets) as person,
            patch.object(filament_sync, "get_spoolman_client") as client,
            ThreadPoolExecutor(2) as pool,
        ):
            client.return_value.list_filaments = AsyncMock(return_value=inventory)
            waiting = person.exec(select(func.pg_backend_pid())).one()
            event.listen(syncing, "before_commit", pause)
            try:
                synced = pool.submit(
                    asyncio.run, filament_sync.sync_from_spoolman(syncing)
                )
                assert reached.wait(20)
                created = pool.submit(
                    create_filament_profile, FilamentProfileCreate(name="Red"), person
                )
                _wait_for_block(pg_presets, waiting, created)
            finally:
                release.set()

            with pytest.raises(HTTPException) as refused:
                created.result(20)
            assert refused.value.status_code == 409
            assert refused.value.detail == "filament_profile_already_exists"
            assert synced.result(20).created == 1
