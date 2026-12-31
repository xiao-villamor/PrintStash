"""Transactional lexical statistics and optional SQLite FTS5 materialization.

Passages remain usable through ranked LIKE if the native index cannot be read
or updated. Native repair works in bounded keyset pages in the background.

The phase names the way words are folded. An index that an earlier release left
``ready`` kept its accents, so it reads as absent here and is built again.
"""

from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache

from printstash_core.search.folding import fold
from printstash_core.search.lexical import frequencies
from sqlalchemy import bindparam, delete, text, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import aliased
from sqlmodel import Session, col, select

from app.db.derived_objects import SEARCH_FTS as FTS_NAME
from app.db.models.search import (
    SearchLexicalPosting,
    SearchLexicalState,
    SearchLexicalTerm,
    SearchPassage,
)

BUILDING = "building_folded"
READY = "ready_folded"


@dataclass(frozen=True)
class LexicalFields:
    title: str
    tags: str
    text: str
    token_count: int


def snapshot(row: SearchPassage) -> LexicalFields:
    return LexicalFields(row.title, row.tags_text, row.text, row.token_count)


def state(session: Session) -> SearchLexicalState:
    dialect = session.get_bind().dialect.name
    insert = sqlite_insert if dialect == "sqlite" else pg_insert
    session.exec(
        insert(SearchLexicalState)
        .values(
            id=1,
            document_count=0,
            total_length=0,
            native_phase="absent",
            native_after_id=0,
        )
        .on_conflict_do_nothing(index_elements=["id"])
    )
    return session.exec(
        select(SearchLexicalState).where(SearchLexicalState.id == 1)
    ).one()


def _record_length(session: Session, old: int, new: int) -> str:
    """Apply a passage's delta and read the native phase under the same lock."""
    if old == new:
        return state(session).native_phase
    change = (
        update(SearchLexicalState)
        .where(col(SearchLexicalState.id) == 1)
        .values(
            document_count=SearchLexicalState.document_count
            + (int(new > 0) - int(old > 0)),
            total_length=SearchLexicalState.total_length + (new - old),
        )
        .returning(col(SearchLexicalState.native_phase))
    )
    phase = session.exec(change).scalar_one_or_none()
    if phase is None:
        # The first document races with other writers to create the singleton.
        state(session)
        phase = session.exec(change).scalar_one()
    return phase


def _mark_broken(session: Session) -> None:
    current = state(session)
    current.native_phase = "broken"
    current.failure_code = "search_fts_unavailable"
    session.add(current)
    session.flush()


def _fts_exists(session: Session) -> bool:
    return (
        session.connection()
        .execute(
            text("SELECT 1 FROM sqlite_master WHERE type='table' AND name=:name"),
            {"name": FTS_NAME},
        )
        .first()
        is not None
    )


def _folded(fields: LexicalFields | None) -> LexicalFields | None:
    if fields is None:
        return None
    return LexicalFields(
        fold(fields.title), fold(fields.tags), fold(fields.text), fields.token_count
    )


def _fts_replace(
    session: Session, id: int, old: LexicalFields | None, new: LexicalFields | None
) -> None:
    connection = session.connection()
    old, new = _folded(old), _folded(new)
    # docsize is an exact shadow belonging to our registered FTS table. It
    # distinguishes indexed rows from rows only present in external content
    # while the bounded initial build is still in progress.
    if (
        old is not None
        and connection.execute(
            text("SELECT 1 FROM search_passages_fts_docsize WHERE id=:id"), {"id": id}
        ).first()
        is not None
    ):
        connection.execute(
            text(
                "INSERT INTO search_passages_fts(search_passages_fts,rowid,title,tags_text,text) VALUES ('delete',:id,:title,:tags,:text)"
            ),
            {"id": id, "title": old.title, "tags": old.tags, "text": old.text},
        )
    if new is not None:
        connection.execute(
            text(
                "INSERT INTO search_passages_fts(rowid,title,tags_text,text) VALUES (:id,:title,:tags,:text)"
            ),
            {"id": id, "title": new.title, "tags": new.tags, "text": new.text},
        )


def replace(
    session: Session,
    row: SearchPassage,
    old: LexicalFields | None,
    *,
    deleted: bool = False,
) -> None:
    """Stage lexical changes; an optional native failure never rolls back content."""
    length, terms = (
        (0, {}) if deleted else frequencies(row.title, row.tags_text, row.text)
    )
    # A new passage has no postings. Give it its final length on the INSERT
    # that allocates its id, before writing the dependent rows.
    new_passage = row.id is None
    row.token_count = length
    session.add(row)
    session.flush()
    assert row.id is not None
    previous: dict[str, float] = {}
    if not new_passage:
        previous = dict(
            session.exec(
                select(SearchLexicalPosting.term, SearchLexicalPosting.frequency).where(
                    SearchLexicalPosting.passage_id == row.id
                )
            ).all()
        )
    old_length = old.token_count if old is not None else 0
    phase = _record_length(session, old_length, length)
    added = terms.keys() - previous.keys()
    removed = previous.keys() - terms.keys()
    changed = [
        {"passage_id": row.id, "term": term, "frequency": frequency}
        for term, frequency in terms.items()
        if previous.get(term) != frequency
    ]
    dialect = session.get_bind().dialect.name
    insert = sqlite_insert if dialect == "sqlite" else pg_insert
    connection = session.connection()
    if added:
        statement = insert(SearchLexicalTerm)
        connection.execute(
            statement.on_conflict_do_update(
                index_elements=["term"],
                set_={"document_frequency": SearchLexicalTerm.document_frequency + 1},
            ),
            [{"term": term, "document_frequency": 1} for term in sorted(added)],
        )
    if removed:
        parameters = [{"removed_term": term} for term in sorted(removed)]
        removed_term = bindparam("removed_term")
        connection.execute(
            update(SearchLexicalTerm)
            .where(col(SearchLexicalTerm.term) == removed_term)
            .values(document_frequency=SearchLexicalTerm.document_frequency - 1),
            parameters,
        )
        connection.execute(
            delete(SearchLexicalTerm).where(
                col(SearchLexicalTerm.term) == removed_term,
                col(SearchLexicalTerm.document_frequency) <= 0,
            ),
            parameters,
        )
        connection.execute(
            delete(SearchLexicalPosting).where(
                col(SearchLexicalPosting.passage_id) == row.id,
                col(SearchLexicalPosting.term) == removed_term,
            ),
            parameters,
        )
    if changed:
        statement = insert(SearchLexicalPosting)
        connection.execute(
            statement.on_conflict_do_update(
                index_elements=["passage_id", "term"],
                set_={"frequency": statement.excluded.frequency},
            ),
            changed,
        )
    if dialect != "sqlite" or phase not in {BUILDING, READY}:
        return
    try:
        with session.begin_nested():
            _fts_replace(session, row.id, old, None if deleted else snapshot(row))
    except DBAPIError:
        _mark_broken(session)


def rebuild_partition(session: Session, *, limit: int = 64) -> int:
    """Create/probe the native index and materialize at most one bounded page."""
    if not 1 <= limit <= 1024:
        raise ValueError("search_rebuild_limit")
    current = state(session)
    sqlite = session.get_bind().dialect.name == "sqlite"
    try:
        with session.begin_nested():
            if current.native_phase not in {BUILDING, READY} or (
                sqlite and not _fts_exists(session)
            ):
                if sqlite:
                    connection = session.connection()
                    connection.execute(text("DROP TABLE IF EXISTS search_passages_fts"))
                    connection.execute(
                        text(
                            "CREATE VIRTUAL TABLE search_passages_fts USING fts5(title,tags_text,text,content='search_passages',content_rowid='id',tokenize='unicode61 remove_diacritics 0')"
                        )
                    )
                current.native_phase = BUILDING
                current.native_after_id = 0
                current.failure_code = None
            if current.native_phase == READY:
                return 0
            rows = session.exec(
                select(SearchPassage)
                .where(
                    col(SearchPassage.id) > current.native_after_id, canonical_passage()
                )
                .order_by(col(SearchPassage.id))
                .limit(limit)
            ).all()
            for row in rows:
                assert row.id is not None
                replace(session, row, snapshot(row))
            if current.native_phase != BUILDING:
                return 0
            if rows:
                last_id = rows[-1].id
                assert last_id is not None
                current.native_after_id = last_id
            if len(rows) < limit:
                current.native_phase = READY
            session.add(current)
            session.flush()
            return len(rows)
    except DBAPIError:
        _mark_broken(session)
        return 0


def capability(session: Session) -> str:
    current = session.get(SearchLexicalState, 1)
    if current is None or current.native_phase != READY:
        return "ranked_like"
    if session.get_bind().dialect.name != "sqlite":
        return "postgres_bm25"
    # The durable status can outlive a restore or extension removal. Preparing
    # a read verifies the table/module without reading any passage content. A
    # savepoint keeps an optional adapter failure out of the caller transaction.
    try:
        with session.begin_nested():
            session.connection().execute(
                text("SELECT rowid FROM search_passages_fts LIMIT 0")
            )
    except DBAPIError:
        return "ranked_like"
    return "fts5"


@lru_cache(maxsize=1)
def canonical_passage():
    """Only the newest supported recipe per authorized segment enters BM25.

    Cache expression construction; every execution reads current recipe rows.
    """
    newer = aliased(SearchPassage)
    return (
        ~select(newer.id)
        .where(
            newer.subject_type == SearchPassage.subject_type,
            newer.subject_id == SearchPassage.subject_id,
            newer.visibility_segment_key == SearchPassage.visibility_segment_key,
            col(newer.recipe_version).in_((1, 2)),
            newer.recipe_version > SearchPassage.recipe_version,
        )
        .correlate(SearchPassage)
        .exists()
    )
