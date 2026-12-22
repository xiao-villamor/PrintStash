"""A statement never reaches the database with an integer no column can hold."""

import asyncio

import pytest
from sqlalchemy import (
    BigInteger,
    Boolean,
    Column,
    MetaData,
    Table,
    create_engine,
    select,
    text,
)

from app.core.errors import ErrorKind
from app.db.integer_range import (
    MAX_INTEGER,
    MIN_INTEGER,
    IntegerOutOfRangeError,
    refuse_unstorable_integers,
)
from app.db.session import (
    SQLiteSessionFactory,
    create_async_session_factory,
    get_engine,
    get_session_factory,
)

_values = Table(
    "probe",
    MetaData(),
    Column("n", BigInteger, primary_key=True),
    Column("flag", Boolean),
)


@pytest.fixture
def database():
    engine = create_engine("sqlite://")
    refuse_unstorable_integers(engine)
    try:
        _values.create(engine)
        yield engine
    finally:
        engine.dispose()


class TestRefuseUnstorableIntegers:
    @pytest.mark.parametrize("value", [MIN_INTEGER, 0, MAX_INTEGER])
    def test_stores_every_integer_a_column_can_hold(self, database, value):
        with database.begin() as connection:
            connection.execute(_values.insert().values(n=value, flag=True))

            assert connection.scalar(select(_values.c.n)) == value

    @pytest.mark.parametrize("value", [MIN_INTEGER - 1, MAX_INTEGER + 1, 10**100])
    @pytest.mark.parametrize(
        "statement",
        [
            pytest.param(
                lambda value: select(_values).where(_values.c.n == value), id="read"
            ),
            pytest.param(
                lambda value: select(_values).where(_values.c.n.in_([1, value])),
                id="read-many",
            ),
            pytest.param(lambda value: _values.insert().values(n=value), id="write"),
            pytest.param(
                lambda value: text("SELECT :n").bindparams(n=value), id="raw-sql"
            ),
        ],
    )
    def test_refuses_an_integer_past_the_column(self, database, statement, value):
        with (
            database.connect() as connection,
            pytest.raises(IntegerOutOfRangeError) as refusal,
        ):
            connection.execute(statement(value))

        assert refusal.value.detail == "integer_out_of_range"
        assert refusal.value.kind is ErrorKind.UNPROCESSABLE

    def test_a_refused_batch_writes_none_of_its_rows(self, database):
        with database.connect() as connection:
            with pytest.raises(IntegerOutOfRangeError):
                connection.execute(_values.insert(), [{"n": 1}, {"n": MAX_INTEGER + 1}])

            assert connection.scalars(select(_values.c.n)).all() == []


class TestApplicationSessions:
    """Every session the application hands out carries the check."""

    @pytest.mark.parametrize(
        "sessions",
        [
            pytest.param(get_session_factory, id="current"),
            pytest.param(lambda: SQLiteSessionFactory(get_engine()), id="configured"),
        ],
    )
    def test_refuses_through_a_session(self, sessions):
        with (
            sessions().scoped_session() as session,
            pytest.raises(IntegerOutOfRangeError),
        ):
            session.execute(text("SELECT :n"), {"n": MAX_INTEGER + 1})

    def test_refuses_through_an_async_session(self):
        async def read() -> None:
            factory = create_async_session_factory("sqlite://")
            try:
                async with factory.async_session() as session:
                    await session.execute(text("SELECT :n"), {"n": MAX_INTEGER + 1})
            finally:
                await factory.dispose()

        with pytest.raises(IntegerOutOfRangeError):
            asyncio.run(read())
