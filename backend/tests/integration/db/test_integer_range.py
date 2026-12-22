"""An integer no column can hold is refused by name, however it is bound."""

import asyncio
import logging

import pytest
from sqlalchemy import (
    BigInteger,
    Column,
    MetaData,
    Table,
    create_engine,
    event,
    select,
    text,
)

from app.core.errors import ErrorKind
from app.db import integer_range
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

_values = Table("probe", MetaData(), Column("n", BigInteger, primary_key=True))


@pytest.fixture
def database():
    engine = create_engine("sqlite://")
    refuse_unstorable_integers(engine)
    try:
        _values.create(engine)
        yield engine
    finally:
        engine.dispose()


def _rows(value: int) -> list[dict[str, int]]:
    return [{"n": 1}, {"n": value}]


_BINDINGS = [
    pytest.param(
        lambda connection, value: connection.execute(_values.insert().values(n=value)),
        id="one-row",
    ),
    pytest.param(
        lambda connection, value: connection.execute(_values.insert(), _rows(value)),
        id="batch",
    ),
    pytest.param(
        lambda connection, value: connection.execute(
            _values.insert().returning(_values.c.n), _rows(value)
        ).all(),
        id="multi-row-insert",
    ),
    pytest.param(
        lambda connection, value: connection.execute(
            select(_values).where(_values.c.n == value)
        ),
        id="comparison",
    ),
    pytest.param(
        lambda connection, value: connection.execute(
            select(_values).where(_values.c.n.in_([1, value]))
        ),
        id="expanding-list",
    ),
    pytest.param(
        lambda connection, value: connection.execute(text("SELECT :n"), {"n": value}),
        id="text",
    ),
    pytest.param(
        lambda connection, value: connection.exec_driver_sql("SELECT ?", (value,)),
        id="driver-positional",
    ),
    pytest.param(
        lambda connection, value: connection.exec_driver_sql("SELECT :n", {"n": value}),
        id="driver-named",
    ),
    pytest.param(
        lambda connection, value: connection.exec_driver_sql(
            "INSERT INTO probe (n) VALUES (?)", [(1,), (value,)]
        ),
        id="driver-batch",
    ),
]


class TestRefuseUnstorableIntegers:
    @pytest.mark.parametrize("value", [MIN_INTEGER, 0, MAX_INTEGER])
    def test_stores_every_integer_a_column_can_hold(self, database, value):
        with database.begin() as connection:
            connection.execute(_values.insert().values(n=value))

            assert connection.scalar(select(_values.c.n)) == value

    @pytest.mark.parametrize("bind", _BINDINGS)
    def test_runs_a_statement_whose_integers_fit(self, database, bind):
        with database.begin() as connection:
            bind(connection, MAX_INTEGER)

    @pytest.mark.parametrize("value", [MIN_INTEGER - 1, MAX_INTEGER + 1, 10**100])
    @pytest.mark.parametrize("bind", _BINDINGS)
    def test_refuses_an_integer_past_the_column(self, database, bind, value):
        with (
            pytest.raises(IntegerOutOfRangeError) as refusal,
            database.begin() as connection,
        ):
            bind(connection, value)

        assert refusal.value.detail == "integer_out_of_range"
        assert refusal.value.kind is ErrorKind.UNPROCESSABLE
        with database.connect() as connection:
            assert connection.scalars(select(_values.c.n)).all() == []

    @pytest.mark.parametrize("listens_first", [True, False])
    def test_other_failure_listeners_still_hear_the_refusal(self, listens_first):
        engine = create_engine("sqlite://")
        heard = []

        def listen():
            event.listen(
                engine, "handle_error", lambda context: heard.append(context.statement)
            )

        if listens_first:
            listen()
        refuse_unstorable_integers(engine)
        if not listens_first:
            listen()

        with engine.connect() as connection, pytest.raises(IntegerOutOfRangeError):
            connection.exec_driver_sql("SELECT ?", (MAX_INTEGER + 1,))

        assert heard == ["SELECT ?"]

    def test_logs_the_statement_without_its_values(self, database, caplog):
        caplog.set_level(logging.WARNING, logger=integer_range.logger.name)

        with database.connect() as connection, pytest.raises(IntegerOutOfRangeError):
            connection.exec_driver_sql("SELECT ?", (MAX_INTEGER + 1,))

        [record] = caplog.records
        assert "SELECT ?" in record.getMessage()
        assert str(MAX_INTEGER + 1) not in record.getMessage()

    def test_leaves_an_overflow_with_another_cause_alone(self, database):
        @event.listens_for(database, "before_cursor_execute")
        def overflow(*_):
            raise OverflowError("cannot convert float infinity to integer")

        with (
            database.connect() as connection,
            pytest.raises(OverflowError, match="float infinity"),
        ):
            connection.execute(text("SELECT :n"), {"n": MAX_INTEGER})


class TestApplicationSessions:
    """Every session the application hands out names the refusal."""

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
