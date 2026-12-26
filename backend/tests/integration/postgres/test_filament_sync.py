"""Two Spoolman syncs at once on PostgreSQL, where a lock wait hides new rows."""

import asyncio
from collections.abc import Iterator
from concurrent.futures import Future, ThreadPoolExecutor
from threading import Event
from time import monotonic
from unittest.mock import AsyncMock, patch

import pytest
from sqlalchemy import Engine, event, func, text
from sqlmodel import Session, create_engine, select

from app.db.migrate import run_migrations
from app.db.models import FilamentProfile
from app.db.url import normalize_database_url
from app.modules.administration import runtime_config
from app.modules.printing import filament_sync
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


def _wait_for_block(
    engine: Engine, waiting: int, pending: Future[filament_sync.SyncResult]
) -> None:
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
    pytest.fail("the second sync did not wait for the first")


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
