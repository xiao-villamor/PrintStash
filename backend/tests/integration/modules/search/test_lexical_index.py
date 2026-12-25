"""Lexical statistics and canonical membership follow the current passages."""

from printstash_core.search.passages import SearchSubject, SubjectType
from sqlmodel import select

from app.db.models import SearchPassage
from app.modules.search.lexical_index import canonical_passage


class TestLexicalStatistics:
    def test_statistics_follow_an_edit_through_last_document_removal(
        self, db_session, make_model
    ):
        from app.core.time import utcnow
        from app.db.models.search import SearchLexicalPosting, SearchLexicalTerm
        from app.modules.search.lexical_index import state
        from app.modules.search.passages import sync_subject

        first, second = make_model("Shared bracket"), make_model("Shared tray")
        counts = state(db_session)

        def refresh(model):
            sync_subject(db_session, SearchSubject(SubjectType.MODEL, model.id))
            lengths = db_session.exec(select(SearchPassage.token_count)).all()
            assert (counts.document_count, counts.total_length) == (
                len(lengths),
                sum(lengths),
            )

        refresh(first)
        refresh(second)
        assert db_session.get(SearchLexicalTerm, "shared").document_frequency == 2
        first.name = "Extra long rounded bracket"
        db_session.add(first)
        refresh(first)
        assert (
            db_session.get(
                SearchLexicalTerm, "shared", populate_existing=True
            ).document_frequency
            == 1
        )

        for model in (first, second):
            model.deleted_at = utcnow()
            db_session.add(model)
            refresh(model)

        assert (counts.document_count, counts.total_length) == (0, 0)
        assert db_session.exec(select(SearchLexicalTerm)).all() == []
        assert db_session.exec(select(SearchLexicalPosting)).all() == []


class TestCanonicalPassage:
    def test_reads_a_new_recipe_after_reusing_the_canonical_predicate(
        self, db_session, make_model, make_search_passage
    ):
        model = make_model("Bracket")
        subject = SearchSubject(SubjectType.MODEL, model.id)
        first = make_search_passage(subject, recipe_version=1)
        statement = select(SearchPassage.id).where(canonical_passage())
        assert db_session.exec(statement).all() == [first.id]

        second = make_search_passage(subject, recipe_version=2)

        assert db_session.exec(statement).all() == [second.id]

    def test_selects_current_recipe_per_visibility_segment(
        self, db_session, make_model, make_search_passage
    ):
        from printstash_core.search.passages import access_identity

        subject = SearchSubject(SubjectType.MODEL, make_model("Bracket").id)
        dependency = SearchSubject(SubjectType.MODEL, make_model("Mount").id)
        key, dependencies = access_identity((dependency,))
        base = make_search_passage(subject, recipe_version=1)
        segment = {
            "visibility_segment_key": key,
            "access_dependencies_json": dependencies,
        }
        make_search_passage(subject, recipe_version=1, **segment)
        current = make_search_passage(subject, recipe_version=2, **segment)

        ids = db_session.exec(select(SearchPassage.id).where(canonical_passage()))

        assert set(ids) == {base.id, current.id}
