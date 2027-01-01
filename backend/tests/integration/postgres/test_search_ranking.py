"""A search on PostgreSQL reads the library's Subjects once, not once per match.

PostgreSQL keeps no index on a materialized list. Checking every matching
passage against a list of visible Subjects reads that list again each time,
which made one common word take minutes in a large library. The plans here
count the Subject rows that a search really reads.
"""

import json
from collections.abc import Iterator

import pytest
from printstash_core.search.passages import SearchSubject, SubjectType
from sqlalchemy import event, text, update
from sqlmodel import Session, col, create_engine

from app.core.time import utcnow
from app.db.migrate import run_migrations
from app.db.models import Model, SearchPassage
from app.db.url import normalize_database_url
from app.modules.search.lexical_index import rebuild_partition
from app.modules.search.passages import sync_subject
from app.modules.search.retrieval import search
from app.schemas.models import ModelFilters
from tests.containers import fresh_postgres_database
from tests.factories import (
    build_collection,
    build_model,
    build_user,
    grant_collection_role,
)
from tests.factories.search_scale import replicate_models

MODELS = 600
SUBJECT_TABLES = {"models", "collections", "documents", "multipart_models"}


@pytest.fixture
def pg_engine() -> Iterator:
    url = fresh_postgres_database("search_ranking")
    run_migrations(url)
    engine = create_engine(normalize_database_url(url))
    try:
        yield engine
    finally:
        engine.dispose()


def _index(session, *models):
    for model in models:
        sync_subject(session, SearchSubject(SubjectType.MODEL, model.id))
    rebuild_partition(session)
    session.commit()


def _subject_rows(node) -> int:
    """Rows a plan reads from the Subject tables or from a list made of them."""
    rows = sum(_subject_rows(child) for child in node.get("Plans", []))
    if node.get("Relation Name") in SUBJECT_TABLES or node["Node Type"] == "CTE Scan":
        rows += node["Actual Loops"] * (
            node["Actual Rows"] + node.get("Rows Removed by Filter", 0)
        )
    return rows


def _search_plans(session, user, query, filters):
    """Plan every passage read of one search, each explained after it ran."""
    reads = []

    def record(conn, cursor, statement, parameters, context, executemany):
        if "search_passages" in statement:
            reads.append((statement, parameters))

    engine = session.get_bind()
    event.listen(engine, "before_cursor_execute", record)
    try:
        found = search(session, user, query, mode="lexical", filters=filters)
    finally:
        event.remove(engine, "before_cursor_execute", record)
    cursor = session.connection().connection.driver_connection
    plans = [
        cursor.execute(
            f"EXPLAIN (ANALYZE, FORMAT JSON) {statement}", parameters
        ).fetchone()[0][0]["Plan"]
        for statement, parameters in reads
    ]
    return found, plans


class TestSearch:
    @pytest.mark.parametrize("filtered", [False, True], ids=["all", "folder"])
    @pytest.mark.parametrize("analyzed", [False, True], ids=["fresh", "analyzed"])
    @pytest.mark.parametrize("superuser", [True, False], ids=["admin", "viewer"])
    def test_reads_the_visible_subjects_a_fixed_number_of_times(
        self, pg_engine, superuser, analyzed, filtered
    ):
        with Session(pg_engine) as session:
            reader = build_user(session, superuser=superuser)
            shared = build_collection(session, "Shared")
            grant_collection_role(session, reader, shared)
            seeds = [build_model(session, "Bracket"), build_model(session, "Gear")]
            _index(session, *seeds)
            replicate_models(session, seeds, None, count=MODELS)
            while rebuild_partition(session):
                pass
            session.execute(update(Model).values(collection_id=shared.id))
            session.execute(
                update(SearchPassage).values(
                    access_dependencies_json=json.dumps([["model", seeds[1].id]])
                )
            )
            session.commit()
            if analyzed:
                session.execute(text("ANALYZE"))
                session.commit()

            filters = ModelFilters(collection=shared.path) if filtered else None

            found, plans = _search_plans(session, reader, "bracket", filters)

            assert found.lexical_backend == "postgres_bm25"
            assert len(found.items) == 30
            assert len(plans) == 3
            assert max(_subject_rows(plan) for plan in plans) <= 8 * MODELS

    @pytest.mark.parametrize("state", ["private", "unfiled", "trashed"])
    def test_a_model_out_of_reach_leaves_the_answer_unchanged(self, pg_engine, state):
        with Session(pg_engine) as session:
            viewer = build_user(session)
            shared = build_collection(session, "Shared")
            grant_collection_role(session, viewer, shared)
            title = build_model(session, "Bracket", collection=shared)
            body = build_model(
                session, "Notes", description="bracket", collection=shared
            )
            _index(session, title, body)
            before = search(session, viewer, "bracket", mode="lexical")
            hidden = build_model(session, "Bracket bracket", collection=shared)
            _index(session, hidden)
            private = build_collection(session, "Private")
            session.execute(
                update(Model)
                .where(col(Model.id) == hidden.id)
                .values(
                    collection_id={"private": private.id, "unfiled": None}.get(
                        state, shared.id
                    ),
                    deleted_at=utcnow() if state == "trashed" else None,
                )
            )
            session.commit()

            after = search(session, viewer, "bracket", mode="lexical")

            assert [item.subject_id for item in after.items] == [title.id, body.id]
            assert after == before
