"""Durable source notifications and bounded, transactional projection pages.

A content writer records one compact source identity. All dependency fanout,
passage construction and lexical maintenance happen in the background. Work and
its cursor commit together; a crash can replay a page without losing a change.
"""

from collections.abc import Iterator
from dataclasses import dataclass
from datetime import datetime, timedelta
from functools import cache

from printstash_core.search.passages import SearchSubject, SubjectType
from sqlalchemy import Integer, String, and_, bindparam, literal, or_, union
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlmodel import Session, col, select

from app.core.logging import get_logger
from app.core.time import ensure_utc, utcnow
from app.db.library_revision import lock_library_revision
from app.db.models import (
    Collection,
    Document,
    File,
    JobKind,
    Model,
    ModelProvenanceSource,
    MultipartModel,
    MultipartModelChoice,
    SearchDependency,
    SearchProjectionRequest,
)
from app.db.projections import NEW_COLLECTION, ContentSource
from app.db.transactions import begin_write
from app.modules.library.library_search import effective_tag_pairs
from app.modules.search.passages import (
    PreparedSubject,
    passage_policy,
    prepare_subjects,
    sync_subject,
)

logger = get_logger(__name__)
PAGE_SIZE = 128
SOURCE_BATCH_SIZE = 8


_SOURCE_KIND = "affected_source_kind"
_SOURCE_ID = "affected_source_id"
_COLLECTION_PREFIX = "affected_collection_prefix"
_AFTER_KIND = "affected_after_kind"
_AFTER_ID = "affected_after_id"
_LIMIT = "affected_limit"


@cache
def _page_read(kind: str, collection_found: bool):
    """Build one source kind's keyset read once; a page only binds its values.

    Building the union costs more than running it for one source, and
    projection reads a page per changed source.
    """
    source_kind = bindparam(_SOURCE_KIND, type_=String)
    source_id = bindparam(_SOURCE_ID, type_=Integer)
    if kind == NEW_COLLECTION:
        return _keyset(
            select(literal("collection").label("kind"), source_id.label("subject_id"))
        )
    statements = [
        select(
            col(SearchDependency.subject_type).label("kind"),
            col(SearchDependency.subject_id).label("subject_id"),
        ).where(
            SearchDependency.source_kind == source_kind,
            SearchDependency.source_id == source_id,
        )
    ]
    if kind in {subject.value for subject in SubjectType}:
        statements.append(select(source_kind, source_id))
    if kind == "model":
        statements.append(
            select(
                literal("multipart_model"), MultipartModelChoice.multipart_model_id
            ).where(MultipartModelChoice.model_id == source_id)
        )
    elif kind == "collection" and collection_found:
        descendants = select(Collection.id).where(
            or_(
                col(Collection.id) == source_id,
                col(Collection.path).like(
                    bindparam(_COLLECTION_PREFIX, type_=String), escape="\\"
                ),
            )
        )
        statements.append(
            select(literal("collection"), Collection.id).where(
                col(Collection.id).in_(descendants)
            )
        )
        for subject_kind, table in (
            ("model", Model),
            ("document", Document),
            ("multipart_model", MultipartModel),
        ):
            statements.append(
                select(literal(subject_kind), table.id).where(
                    col(table.collection_id).in_(descendants)
                )
            )
    elif kind == "file":
        statements.append(
            select(literal("model"), File.model_id).where(File.id == source_id)
        )
    elif kind == "provenance":
        statements.append(
            select(literal("model"), ModelProvenanceSource.model_id).where(
                ModelProvenanceSource.id == source_id
            )
        )
    elif kind == "tag":
        pairs = effective_tag_pairs().subquery()
        statements.append(
            select(literal("model"), pairs.c.model_id).where(
                pairs.c.tag_id == source_id
            )
        )
    return _keyset(union(*statements))


def _keyset(statement):
    """Page ``statement``'s (kind, subject_id) rows after the bound cursor."""
    subjects = statement.subquery()
    after_kind = bindparam(_AFTER_KIND, type_=String)
    return (
        select(subjects.c.kind, subjects.c.subject_id)
        .where(
            or_(
                subjects.c.kind > after_kind,
                and_(
                    subjects.c.kind == after_kind,
                    subjects.c.subject_id > bindparam(_AFTER_ID, type_=Integer),
                ),
            )
        )
        .order_by(subjects.c.kind, subjects.c.subject_id)
        .limit(bindparam(_LIMIT, type_=Integer))
    )


def _page(session: Session, source: ContentSource, after: tuple[str, int], limit: int):
    params: dict[str, object] = {
        _SOURCE_KIND: source.kind,
        _SOURCE_ID: source.id,
        _AFTER_KIND: after[0],
        _AFTER_ID: after[1],
        _LIMIT: limit,
    }
    collection = (
        session.get(Collection, source.id) if source.kind == "collection" else None
    )
    if collection is not None:
        prefix = (
            collection.path.replace("\\", "\\\\")
            .replace("%", "\\%")
            .replace("_", "\\_")
        )
        params[_COLLECTION_PREFIX] = prefix + "/%"
    return session.exec(
        _page_read(source.kind, collection is not None), params=params
    ).all()


def affected_subjects(
    session: Session, source: ContentSource
) -> Iterator[SearchSubject]:
    """Keyset the union, including dependencies for relationships now removed."""
    after = ("", 0)
    while rows := _page(session, source, after, PAGE_SIZE):
        for kind, id in rows:
            yield SearchSubject(SubjectType(kind), id)
        after = tuple(rows[-1])


class LibraryProjection:
    def refresh(self, session: Session, sources: tuple[ContentSource, ...]) -> None:
        """Register changes in the caller's transaction; never render or commit."""
        # A request row is locked after the library revision row, never before.
        lock_library_revision(session)
        insert = (
            pg_insert
            if session.get_bind().dialect.name == "postgresql"
            else sqlite_insert
        )
        now = utcnow()
        if sources:
            statement = insert(SearchProjectionRequest)
            excluded = statement.excluded
            session.connection().execute(
                statement.on_conflict_do_update(
                    index_elements=["source_kind", "source_id"],
                    set_={
                        "revision": col(SearchProjectionRequest.revision) + 1,
                        "cursor_kind": excluded.cursor_kind,
                        "cursor_id": excluded.cursor_id,
                        "attempts": excluded.attempts,
                        "next_attempt_at": excluded.next_attempt_at,
                        "error_code": excluded.error_code,
                        "updated_at": excluded.updated_at,
                    },
                ),
                [
                    dict(
                        source_kind=source.kind,
                        source_id=source.id,
                        revision=1,
                        cursor_kind="",
                        cursor_id=0,
                        attempts=0,
                        next_attempt_at=now,
                        error_code=None,
                        created_at=now,
                        updated_at=now,
                    )
                    for source in sources
                ],
            )
            from app.modules.work.submission import nudge_after_commit

            # The request row is the intent; the nudge only makes it prompt.
            nudge_after_commit(session, JobKind.SEARCH_PROJECT)


@dataclass(frozen=True)
class PreparedRequest:
    """A bounded prefix guarded by its source revision and cursor."""

    request_id: int
    source: ContentSource
    created_at: datetime
    revision: int
    cursor: tuple[str, int]
    subjects: tuple[SearchSubject, ...]
    exhausted: bool

    def matches(self, request: SearchProjectionRequest) -> bool:
        # SQLite may reuse a completed request's rowid. The next request can
        # start at the very same revision and cursor, even for the same source.
        return (
            self.source.kind == request.source_kind
            and self.source.id == request.source_id
            and self.created_at == ensure_utc(request.created_at)
            and self.revision == request.revision
            and self.cursor == (request.cursor_kind, request.cursor_id)
        )


@dataclass(frozen=True)
class PreparedPage:
    """Source prefixes sharing bounded preparation, with independent recovery."""

    requests: tuple[PreparedRequest, ...]
    subjects: tuple[tuple[SearchSubject, PreparedSubject], ...]


def prepare_pending(session: Session, *, limit: int = 8) -> PreparedPage | None:
    """Read at most limit distinct Subjects, outside the writer transaction."""
    if not 1 <= limit <= PAGE_SIZE:
        raise ValueError("search_projection_limit")
    requests = session.exec(
        select(SearchProjectionRequest)
        .where(SearchProjectionRequest.next_attempt_at <= utcnow())
        .order_by(
            col(SearchProjectionRequest.next_attempt_at),
            col(SearchProjectionRequest.id),
        )
        .limit(SOURCE_BATCH_SIZE)
    ).all()
    if not requests:
        return None
    pages: list[PreparedRequest] = []
    subjects: list[SearchSubject] = []
    seen: set[SearchSubject] = set()
    for request in requests:
        if request.id is None:
            raise RuntimeError("search_projection_request_missing")
        source = ContentSource(request.source_kind, request.source_id)
        cursor = (request.cursor_kind, request.cursor_id)
        rows = _page(session, source, cursor, limit)
        prefix: list[SearchSubject] = []
        for kind, id in rows:
            subject = SearchSubject(SubjectType(kind), id)
            if subject not in seen:
                if len(subjects) == limit:
                    break
                subjects.append(subject)
                seen.add(subject)
            prefix.append(subject)
        if rows and not prefix:
            # Never advance past an uncovered Subject. Other sources may still
            # share the Subjects already in this bounded preparation.
            continue
        pages.append(
            PreparedRequest(
                request.id,
                source,
                ensure_utc(request.created_at),
                request.revision,
                cursor,
                tuple(prefix),
                len(rows) < limit and len(prefix) == len(rows),
            )
        )
    return PreparedPage(
        tuple(pages),
        prepare_subjects(session, tuple(subjects)),
    )


def apply_prepared(session: Session, page: PreparedPage) -> int | None:
    """Fence every source before publication; recover each source independently.

    A stale batch returns None so the caller prepares fresh content. A later
    change outside this batch remains owed through its own durable request.
    """
    begin_write(session, immediate=True)
    # Preserve the lock order shared by all PostgreSQL library writers.
    lock_library_revision(session)
    # Lock the bounded batch in a consistent order, then publish in the
    # original preparation order only after every request has been checked.
    locked = session.exec(
        select(SearchProjectionRequest)
        .where(
            col(SearchProjectionRequest.id).in_([r.request_id for r in page.requests])
        )
        .order_by(col(SearchProjectionRequest.id))
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    by_id = {request.id: request for request in locked}
    requests: list[tuple[PreparedRequest, SearchProjectionRequest]] = []
    for source in page.requests:
        request = by_id.get(source.request_id)
        if request is None or not source.matches(request):
            return None
        requests.append((source, request))

    prepared = dict(page.subjects)
    applied: set[SearchSubject] = set()
    completed = False
    policy = None
    for source, request in requests:
        published: set[SearchSubject] = set()
        try:
            with session.begin_nested():
                for subject in source.subjects:
                    if subject not in applied:
                        current = prepared[subject]
                        if policy is None and current.projection is not None:
                            policy = passage_policy(session)
                        sync_subject(session, subject, prepared=current, policy=policy)
                        published.add(subject)
                if source.exhausted:
                    session.delete(request)
                else:
                    last = source.subjects[-1]
                    request.cursor_kind = last.subject_type.value
                    request.cursor_id = last.subject_id
                    request.next_attempt_at = utcnow()
                    request.updated_at = utcnow()
                    session.add(request)
                session.flush()
        except Exception:
            logger.exception(
                "Search projection page deferred",
                extra={
                    "source_kind": request.source_kind,
                    "source_id": request.source_id,
                },
            )
            request.attempts += 1
            request.next_attempt_at = utcnow() + timedelta(
                seconds=min(2 ** min(request.attempts, 8), 300)
            )
            request.error_code = "projection_failed"
            session.add(request)
            session.flush()
            continue
        # Rolled-back work cannot satisfy another source's overlapping prefix.
        applied.update(published)
        completed = True
    return max(len(applied), 1) if completed else 0


def process_pending(session: Session, *, limit: int = 8) -> int:
    """Stage at most one page; caller commits the page and durable checkpoint.

    Reads and writes in the caller's one transaction, for a caller that already
    holds the writer or does not care how long it is held. The projection Job
    prepares on a read snapshot instead and applies in a short transaction.
    Expensive inference never executes here.
    """
    page = prepare_pending(session, limit=limit)
    if page is None:
        return 0
    return apply_prepared(session, page) or 0
