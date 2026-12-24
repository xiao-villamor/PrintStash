"""Invalidation clears stale retries without losing failures for other passages."""

from printstash_core.search.passages import SearchSubject, SubjectType
from sqlmodel import select

from app.db.models import SearchIndexFailure
from app.modules.search.invalidation import invalidate_passage


class TestInvalidatePassage:
    def test_clears_only_the_target_passages_failures(
        self,
        db_session,
        make_model,
        make_search_passage,
        make_embedding_space,
        make_index_generation,
        make_search_index_failure,
    ):
        subject = SearchSubject(SubjectType.MODEL, make_model().id)
        target = make_search_passage(subject)
        neighbor = make_search_passage(subject, chunk_index=1)
        generation = make_index_generation(make_embedding_space())
        make_search_index_failure(generation, target)
        make_search_index_failure(generation, neighbor)

        removed = invalidate_passage(db_session, target.id)
        db_session.commit()

        assert removed == 0
        assert db_session.exec(select(SearchIndexFailure.passage_id)).all() == [
            neighbor.id
        ]
