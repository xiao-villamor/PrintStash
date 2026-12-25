"""Spelling recovery reads the few words it needs, however large the vocabulary."""

import pytest
from printstash_core.search.names import one_edit_apart
from sqlalchemy import insert, text

from app.db.models import SearchLexicalTerm
from app.modules.search.vocabulary import nearby_terms
from tests.fakes.sqlite_work import sqlite_work


def _index_words(session, words):
    session.execute(
        insert(SearchLexicalTerm.__table__),
        [{"term": word, "document_frequency": 1} for word in words],
    )
    session.commit()


class TestNearbyTerms:
    @pytest.mark.parametrize(
        ("token", "nearby", "distant"),
        [
            pytest.param(
                "bracket",
                ["bracket", "brackets", "brcket", "rbacket", "xbracket", "brackét"],
                ["brackish", "bracketed", "ébracket", "racked"],
                id="latin",
            ),
            pytest.param(
                "12399",
                ["12399", "1239", "12389", "123990", "21399", "123é99"],
                ["12388", "1239900", "00399"],
                id="digits",
            ),
            pytest.param(
                "azote",
                ["azote", "azotes", "azute", "zaote"],
                ["azimut", "aztec"],
                id="last-letter",
            ),
            pytest.param(
                "soporté",
                ["soporté", "soporte", "soportés", "soprté"],
                ["soportar"],
                id="accent",
            ),
            pytest.param(
                "кронштейн",
                ["кронштейн", "кронштейны", "кроштейн", "рконштейн"],
                ["кронштадт"],
                id="cyrillic",
            ),
            pytest.param(
                "三角支架座",
                ["三角支架座", "三角支架", "三角支撑座", "三角支架底座"],
                ["三角尺", "支架座"],
                id="han",
            ),
        ],
    )
    def test_finds_only_the_single_edits(self, db_session, token, nearby, distant):
        _index_words(db_session, [*nearby, *distant])
        assert nearby_terms(db_session, token) == tuple(sorted(nearby))

    def test_agrees_with_a_full_vocabulary_scan(self, db_session):
        leading, letters = "ab1", "ab1é"
        words = [
            a + b + c + d + e + tail
            for a in leading
            for b in leading
            for c in letters
            for d in letters
            for e in letters
            for tail in ("", "a", "ж")
        ]
        _index_words(db_session, words)
        for token in ("ab1éa", "aabba", "1bé1é", "1111a"):
            assert nearby_terms(db_session, token) == tuple(
                sorted(w for w in words if w == token or one_edit_apart(token, w))
            )

    def test_returns_nothing_for_an_unknown_word(self, db_session):
        _index_words(db_session, ["bracket"])
        assert nearby_terms(db_session, "zzzzqq") == ()

    @pytest.mark.parametrize("analyzed", [False, True], ids=["fresh", "analyzed"])
    def test_ignores_how_many_words_share_the_beginning(self, db_session, analyzed):
        def measure():
            if analyzed:
                db_session.execute(text("ANALYZE"))
            with sqlite_work(db_session) as work:
                found = nearby_terms(db_session, "print00500")
            return found, work.instructions

        try:
            _index_words(db_session, [f"print{i:05d}" for i in range(1000)])
            before, small = measure()
            _index_words(db_session, [f"print{i:05d}" for i in range(1000, 20000)])
            after, large = measure()
        finally:
            db_session.execute(text("DROP TABLE IF EXISTS sqlite_stat1"))
            db_session.commit()
        assert set(before) <= set(after)
        assert "print00500" in after
        assert large <= small * 2
