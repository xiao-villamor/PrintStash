"""Independent transactions against a disposable printing database."""

from collections.abc import Iterator
from pathlib import Path

import pytest
from sqlalchemy import Engine, event
from sqlmodel import SQLModel

from app.db.session import _set_sqlite_pragmas, create_engine
from app.db.url import normalize_database_url
from tests.containers import fresh_postgres_database


@pytest.fixture(
    params=["sqlite", pytest.param("postgresql", marks=pytest.mark.postgres)]
)
def race_engine(request: pytest.FixtureRequest, tmp_path: Path) -> Iterator[Engine]:
    url = (
        f"sqlite:///{tmp_path / 'race.db'}"
        if request.param == "sqlite"
        else fresh_postgres_database("printing_races")
    )
    engine = create_engine(normalize_database_url(url))
    if request.param == "sqlite":
        event.listen(engine, "connect", _set_sqlite_pragmas)
    try:
        SQLModel.metadata.create_all(engine)
        yield engine
    finally:
        engine.dispose()
