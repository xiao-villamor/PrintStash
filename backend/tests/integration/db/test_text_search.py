"""Searches ignore case and accents in every alphabet, and take what was typed literally.

SQLite folds only A to Z by itself. When this goes red, a person who types the
exact name of a collection, document or part in Cyrillic, Greek or accented Latin
is told that it does not exist.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator

import pytest
from sqlalchemy import literal, null, select, text
from sqlmodel import Session, create_engine

from app.db.session import create_async_engine_for_db
from app.db.text_search import contains_text, register_sqlite_text_functions
from app.db.url import normalize_database_url
from tests.containers import fresh_postgres_database


@pytest.fixture(scope="module")
def pg_url() -> str:
    return normalize_database_url(fresh_postgres_database("text_search"))


@pytest.fixture(
    params=[
        pytest.param("sqlite", id="sqlite"),
        pytest.param("postgresql", id="postgres", marks=pytest.mark.postgres),
    ]
)
def database(request: pytest.FixtureRequest, db_session: Session) -> Iterator[Session]:
    if request.param == "sqlite":
        yield db_session
        return
    engine = create_engine(request.getfixturevalue("pg_url"))
    try:
        with Session(engine) as session:
            yield session
    finally:
        engine.dispose()


def _matches(session: Session, stored: str, needle: str) -> bool:
    return bool(
        session.execute(select(contains_text(literal(stored), needle))).scalar()
    )


class TestRegisterSqliteTextFunctions:
    @pytest.mark.parametrize("value", [None, 7], ids=["null", "number"])
    def test_keeps_a_value_that_is_not_text(self, value) -> None:
        with sqlite3.connect(":memory:") as connection:
            register_sqlite_text_functions(connection)

            row = connection.execute("SELECT printstash_casefold(?)", (value,))

            assert row.fetchone() == (value,)

    @pytest.mark.asyncio
    async def test_reaches_async_connections(self) -> None:
        engine = create_async_engine_for_db("sqlite:///:memory:")
        try:
            async with engine.connect() as connection:
                row = await connection.execute(
                    text("SELECT printstash_casefold('Принтер')")
                )
                assert row.scalar_one() == "принтер"
        finally:
            await engine.dispose()


class TestContainsText:
    @pytest.mark.parametrize(
        ("stored", "needle"),
        [
            ("Принтер", "Принтер"),
            ("Принтер", "принтер"),
            ("Принтер", "ПРИНТЕР"),
            ("Принтер", "ринтер"),
            ("Émile", "émile"),
            ("Parts", "PART"),
            ("工具 box", "工具"),
        ],
    )
    def test_ignores_case_in_every_alphabet(
        self, database: Session, stored: str, needle: str
    ) -> None:
        assert _matches(database, stored, needle)

    @pytest.mark.parametrize(
        ("stored", "needle"),
        [
            ("Принтер", "Сканер"),
            ("Деталь А", "Деталь_А"),
            ("Деталь А", "Де%А"),
            ("Деталь А", "Деталь\\ А"),
            ("Part A", "Part_A"),
            ("Part A", "P%A"),
        ],
    )
    def test_refuses_text_without_the_literal_needle(
        self, database: Session, stored: str, needle: str
    ) -> None:
        assert not _matches(database, stored, needle)

    @pytest.mark.parametrize("needle", ["скидка 50%", "a_b", "Д_1", "путь\\Имя"])
    def test_finds_wildcard_characters_as_typed(
        self, database: Session, needle: str
    ) -> None:
        assert _matches(database, f"x {needle.upper()} y", needle)

    @pytest.mark.parametrize(
        ("stored", "needle"),
        [
            pytest.param("Calibración", "calibracion", id="unaccented-needle"),
            pytest.param("Calibracion", "CALIBRACIÓN", id="unaccented-text"),
            pytest.param("Calibracio\u0301n", "calibración", id="decomposed-text"),
            pytest.param("Calibración", "calibracio\u0301n", id="decomposed-needle"),
            pytest.param("Can’t stop", "can't", id="typographic-apostrophe"),
            pytest.param("Straße", "strasse", id="sharp-s"),
        ],
    )
    def test_reads_every_spelling_alike(
        self, database: Session, stored: str, needle: str
    ) -> None:
        assert _matches(database, stored, needle)

    def test_keeps_a_mark_that_makes_another_letter(self, database: Session) -> None:
        assert not _matches(database, "が", "か")

    @pytest.mark.parametrize("needle", ["part", "деталь"])
    def test_matches_nothing_in_an_absent_text(
        self, database: Session, needle: str
    ) -> None:
        found = database.execute(select(contains_text(null(), needle))).scalar()

        assert found is None

    def test_matches_a_final_sigma_on_sqlite(self, db_session: Session) -> None:
        assert _matches(db_session, "ΟΔΟΣ 3", "οδοσ")
