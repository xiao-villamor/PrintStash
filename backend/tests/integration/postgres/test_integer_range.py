"""PostgreSQL refuses a wide integer on the server, and the refusal has a name."""

from collections.abc import Iterator

import pytest
from sqlalchemy import (
    BigInteger,
    Column,
    Engine,
    Integer,
    MetaData,
    Table,
    create_engine,
    select,
    text,
)
from sqlalchemy.exc import DataError

from app.db.integer_range import (
    MAX_INTEGER,
    IntegerOutOfRangeError,
    refuse_unstorable_integers,
)
from app.db.url import normalize_database_url
from tests.containers import fresh_postgres_database

_values = Table(
    "probe",
    MetaData(),
    Column("id", Integer, primary_key=True),
    Column("n", BigInteger),
)


@pytest.fixture
def pg_values() -> Iterator[Engine]:
    engine = create_engine(
        normalize_database_url(fresh_postgres_database("integer_range"))
    )
    refuse_unstorable_integers(engine)
    try:
        _values.create(engine)
        yield engine
    finally:
        engine.dispose()


class TestPostgresIntegerRange:
    @pytest.mark.parametrize(
        "bind",
        [
            pytest.param(
                lambda connection, value: connection.execute(
                    select(_values).where(_values.c.id == value)
                ),
                id="identifier",
            ),
            pytest.param(
                lambda connection, value: connection.execute(
                    _values.insert(), [{"n": 1}, {"n": value}]
                ),
                id="batch",
            ),
            pytest.param(
                lambda connection, value: connection.execute(
                    _values.insert().returning(_values.c.id), [{"n": 1}, {"n": value}]
                ),
                id="multi-row-insert",
            ),
        ],
    )
    def test_refuses_an_integer_past_the_column(self, pg_values, bind) -> None:
        with (
            pytest.raises(IntegerOutOfRangeError),
            pg_values.begin() as connection,
        ):
            bind(connection, MAX_INTEGER + 1)

        with pg_values.connect() as connection:
            assert connection.execute(select(_values)).all() == []

    def test_leaves_an_overflowing_calculation_alone(self, pg_values) -> None:
        with (
            pg_values.connect() as connection,
            pytest.raises(DataError, match="out of range"),
        ):
            connection.execute(
                text("SELECT CAST(:n AS bigint) + 1"), {"n": MAX_INTEGER}
            )
