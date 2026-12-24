"""Invalidation clears stale retries without losing failures for other passages."""

import pytest
from printstash_core.search.passages import SearchSubject, SubjectType
from sqlalchemy import event
from sqlmodel import Session, create_engine, select

from app.db.migrate import run_migrations
from app.db.models import PassageVector, SearchIndexFailure
from app.db.url import normalize_database_url
from app.modules.search.invalidation import invalidate_passage
from tests.containers import fresh_postgres_database


class TestInvalidatePassage:
    @pytest.fixture(name="db_session")
    def cleanup_session(self, request, db_session):
        if getattr(request, "param", "sqlite") == "sqlite":
            yield db_session
            return
        url = fresh_postgres_database("search_cleanup")
        run_migrations(url)
        engine = create_engine(normalize_database_url(url))
        try:
            with Session(engine) as session:
                yield session
        finally:
            engine.dispose()

    @pytest.fixture
    def indexed_neighbors(
        self,
        db_session,
        make_model,
        make_search_passage,
        make_embedding_space,
        make_index_generation,
        make_passage_vector,
        make_search_index_failure,
    ):
        def populate(size):
            subject = SearchSubject(SubjectType.MODEL, make_model().id)
            target = make_search_passage(subject)
            neighbor = make_search_passage(subject, chunk_index=1)
            space = make_embedding_space()
            active = make_index_generation(space)
            keep = make_passage_vector(active, passage=neighbor)
            make_search_index_failure(active, target)
            make_search_index_failure(active, neighbor)
            for _ in range(size):
                make_passage_vector(
                    make_index_generation(space, active=False), passage=target
                )
            target_id, neighbor_id, keep_id = target.id, neighbor.id, keep.id
            db_session.expunge_all()
            return target_id, neighbor_id, keep_id

        return populate

    @pytest.mark.parametrize(
        "size,batches",
        [(0, 0), (1, 1), (128, 1), (129, 2)],
        ids=["empty", "single", "full", "next-page"],
    )
    def test_bounds_vector_cleanup_by_batch(
        self,
        db_session,
        sql_statements,
        indexed_neighbors,
        size,
        batches,
    ):
        target_id, neighbor_id, keep_id = indexed_neighbors(size)

        with sql_statements.recording():
            removed = invalidate_passage(db_session, target_id)
        db_session.commit()

        assert removed == size
        assert db_session.exec(select(PassageVector.id)).all() == [keep_id]
        assert db_session.exec(select(SearchIndexFailure.passage_id)).all() == [
            neighbor_id
        ]
        assert invalidate_passage(db_session, target_id) == 0
        assert sql_statements.max_bound_parameters <= 128
        assert sql_statements.count <= 2 * batches + 2

    @pytest.mark.parametrize(
        "db_session",
        [
            pytest.param("sqlite", id="sqlite"),
            pytest.param("postgresql", id="postgres", marks=pytest.mark.postgres),
        ],
        indirect=True,
    )
    def test_retries_after_the_second_batch_is_interrupted(
        self, db_session, indexed_neighbors
    ):
        target_id, neighbor_id, keep_id = indexed_neighbors(129)
        original = set(db_session.exec(select(PassageVector.id)))
        connection = db_session.connection()
        batches = []

        def interrupt(conn, cursor, statement, params, context, many):
            if (
                context.isdelete
                and context.compiled.statement.table.name == PassageVector.__tablename__
            ):
                batches.append(len(params))
                if len(batches) == 2:
                    raise InterruptedError("second batch")

        event.listen(connection, "before_cursor_execute", interrupt)
        try:
            with pytest.raises(InterruptedError, match="second batch"):
                invalidate_passage(db_session, target_id)
        finally:
            event.remove(connection, "before_cursor_execute", interrupt)
            db_session.rollback()

        assert batches == [128, 1]
        assert len(original) == 130
        assert set(db_session.exec(select(PassageVector.id))) == original
        assert set(db_session.exec(select(SearchIndexFailure.passage_id))) == {
            target_id,
            neighbor_id,
        }
        assert invalidate_passage(db_session, target_id) == 129
        db_session.commit()
        assert db_session.exec(select(PassageVector.id)).all() == [keep_id]
        assert db_session.exec(select(SearchIndexFailure.passage_id)).all() == [
            neighbor_id
        ]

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
