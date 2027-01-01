"""Simultaneous inventory writes keep one balance and one source of rolls.

SQLite orders writers by its single lock and PostgreSQL by the configuration
row. If this goes red, two administrators weighing at once lose a weighing, a
retry counts twice, or an installation ends up with two inventories.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier
from typing import Any
from uuid import UUID

import pytest
from fastapi import Response
from sqlalchemy import Engine, event
from sqlmodel import Session, create_engine, select

from app.api.v1.spoolman import SpoolmanUpdate, update_status
from app.core.errors import ErrorKind, OperationError
from app.db.migrate import run_migrations
from app.db.models import LocalSpool, LocalSpoolMovement, SystemConfig, User
from app.db.session import _set_sqlite_pragmas
from app.db.url import normalize_database_url
from app.modules.printing.spool_inventory import stock
from app.schemas.editing import EditPrecondition
from app.schemas.spool_inventory import SpoolCreate, SpoolUpdate, SpoolWeigh
from tests._vault_database import create_vault_database
from tests.containers import fresh_postgres_database
from tests.factories import build_local_spool, build_system_config, build_user

type Command = Callable[[Session, User], Any]

FIRST_OPERATION = UUID("00000000-0000-4000-8000-000000000001")
SECOND_OPERATION = UUID("00000000-0000-4000-8000-000000000002")


@pytest.fixture(
    params=["sqlite", pytest.param("postgresql", marks=pytest.mark.postgres)]
)
def engine(request: pytest.FixtureRequest, tmp_path: Path) -> Iterator[Engine]:
    if request.param == "sqlite":
        path = tmp_path / "vault.sqlite"
        create_vault_database(path)
        database = create_engine(f"sqlite:///{path}")
        event.listen(database, "connect", _set_sqlite_pragmas)
    else:
        url = fresh_postgres_database("spool_inventory")
        run_migrations(url)
        database = create_engine(normalize_database_url(url))
    try:
        yield database
    finally:
        database.dispose()


@pytest.fixture
def admin_id(engine: Engine) -> int:
    with Session(engine) as session:
        if session.get(SystemConfig, 1) is None:
            build_system_config(session)
        admin = build_user(session, superuser=True)
        assert admin.id is not None
        return admin.id


@pytest.fixture
def spool_id(engine: Engine, admin_id: int) -> int:
    with Session(engine) as session:
        spool = build_local_spool(session, "Shared roll")
        assert spool.id is not None
        return spool.id


def _together(engine: Engine, admin_id: int, *commands: Command) -> list[Any]:
    """Run the commands at once; a refused one yields its error."""
    ready = Barrier(len(commands), timeout=30)

    def run(command: Command) -> Any:
        with Session(engine) as session:
            actor = session.get_one(User, admin_id)
            ready.wait()
            try:
                return command(session, actor)
            except OperationError as refused:
                return refused

    with ThreadPoolExecutor(len(commands)) as workers:
        return list(workers.map(run, commands))


def _weigh(spool_id: int, operation_id: UUID, grams: int) -> Command:
    payload = SpoolWeigh.model_validate(
        {
            "revision": 1,
            "operation_id": operation_id,
            "kind": "adjust",
            "grams": grams,
            "reason": "Test print",
        }
    )
    return lambda session, actor: stock.weigh(session, actor, spool_id, payload)


def _create(session: Session, actor: User) -> Any:
    payload = SpoolCreate.model_validate(
        {
            "operation_id": FIRST_OPERATION,
            "name": "First roll",
            "material": "PLA",
            "initial_g": 1000,
            "remaining_g": 1000,
        }
    )
    return stock.create(session, actor, payload)


def _configure_spoolman(session: Session, actor: User) -> Any:
    return asyncio.run(
        update_status(
            SpoolmanUpdate(base_url="http://spoolman.local:7912"),
            Response(),
            session=session,
            actor=actor,
            precondition=EditPrecondition(),
        )
    )


def _refusals(outcomes: list[Any]) -> list[str]:
    return [item.code for item in outcomes if isinstance(item, OperationError)]


class TestCreate:
    def test_a_simultaneous_retry_registers_one_roll(
        self, engine: Engine, admin_id: int
    ) -> None:
        first, retry = _together(engine, admin_id, _create, _create)

        assert first == retry
        with Session(engine) as session:
            assert len(session.exec(select(LocalSpool)).all()) == 1

    def test_only_one_inventory_wins_the_first_configuration(
        self, engine: Engine, admin_id: int
    ) -> None:
        outcomes = _together(engine, admin_id, _create, _configure_spoolman)

        assert _refusals(outcomes) in (
            ["spoolman_inventory_active"],
            ["local_inventory_active"],
        )
        with Session(engine) as session:
            config = session.get_one(SystemConfig, 1)
            rolls = session.exec(select(LocalSpool)).all()
            assert config.local_inventory_enabled is (config.spoolman_base_url is None)
            assert config.local_inventory_enabled is (len(rolls) == 1)

    def test_leaves_nothing_behind_when_the_opening_movement_fails(
        self, engine: Engine, admin_id: int
    ) -> None:
        def refuse(_mapper, _connection, _movement) -> None:
            raise OperationError("disk_full", kind=ErrorKind.CAPACITY)

        event.listen(LocalSpoolMovement, "before_insert", refuse)
        try:
            outcomes = _together(engine, admin_id, _create)
        finally:
            event.remove(LocalSpoolMovement, "before_insert", refuse)

        assert _refusals(outcomes) == ["disk_full"]
        with Session(engine) as session:
            assert session.exec(select(LocalSpool)).all() == []
            assert not session.get_one(SystemConfig, 1).local_inventory_enabled


class TestUpdate:
    def test_only_one_of_two_edits_from_the_same_revision_is_saved(
        self, engine: Engine, admin_id: int, spool_id: int
    ) -> None:
        def rename(name: str) -> Command:
            payload = SpoolUpdate(revision=1, name=name)
            return lambda session, actor: stock.update(
                session, actor, spool_id, payload
            )

        outcomes = _together(engine, admin_id, rename("Left"), rename("Right"))

        assert _refusals(outcomes) == ["spool_changed"]
        with Session(engine) as session:
            assert session.get_one(LocalSpool, spool_id).revision == 2

    def test_refuses_an_administrator_whose_rights_were_removed(
        self, engine: Engine, admin_id: int, spool_id: int
    ) -> None:
        def demoted(session: Session, actor: User) -> Any:
            with Session(engine) as other:
                other.get_one(User, admin_id).is_superuser = False
                other.commit()
            return stock.update(
                session, actor, spool_id, SpoolUpdate(revision=1, name="Taken")
            )

        outcomes = _together(engine, admin_id, demoted)

        assert _refusals(outcomes) == ["admin_required"]
        with Session(engine) as session:
            assert session.get_one(LocalSpool, spool_id).name == "Shared roll"


class TestWeigh:
    def test_only_one_of_two_weighings_from_the_same_revision_counts(
        self, engine: Engine, admin_id: int, spool_id: int
    ) -> None:
        outcomes = _together(
            engine,
            admin_id,
            _weigh(spool_id, FIRST_OPERATION, -60),
            _weigh(spool_id, SECOND_OPERATION, -60),
        )

        assert _refusals(outcomes) == ["spool_changed"]
        with Session(engine) as session:
            assert session.get_one(LocalSpool, spool_id).remaining_mg == 940_000
            assert len(session.exec(select(LocalSpoolMovement)).all()) == 2

    def test_a_simultaneous_retry_counts_once(
        self, engine: Engine, admin_id: int, spool_id: int
    ) -> None:
        weighing = _weigh(spool_id, FIRST_OPERATION, -60)

        first, retry = _together(engine, admin_id, weighing, weighing)

        assert first == retry
        assert first.remaining_g == 940
