"""The collection tree served a level, a lookup or a search page at a time.

Returning the whole tree on every page load is what made a 9,000-collection
library take a minute to open (#295). These reads return one page, and the
work behind a page is bounded by the page: a fixed number of statements, none
binding a parameter per collection in the library. Subtree totals still cover
the whole subtree, counted in one grouped query per page.

Visibility is the RBAC scope as a subquery. Recursive grants reach descendants.
The roots of a non-administrator's tree are the visible collections whose
parents they cannot see.
"""

from __future__ import annotations

import base64
import binascii
import json
from dataclasses import dataclass
from functools import lru_cache
from typing import Any, Iterable, Sequence

from sqlalchemy import Select, and_, bindparam, func, or_
from sqlalchemy import select as sa_select
from sqlalchemy.orm import Session as SASession
from sqlalchemy.orm import aliased
from sqlmodel import Session, col, select
from sqlmodel.sql.expression import SelectOfScalar

from app.core.errors import ErrorKind, OperationError
from app.db.models import (
    Collection,
    CollectionPermission,
    CollectionRole,
    CollectionTagLink,
    Model,
    Tag,
    User,
)
from app.db.scopes import live
from app.db.text_search import contains_text
from app.modules.identity import rbac
from app.schemas.models import (
    CollectionGrantPage,
    CollectionGrantRead,
    CollectionLookupRead,
    CollectionNodeRead,
    CollectionPage,
)

CHILDREN_LIMIT_MAX = 500
SEARCH_LIMIT_MAX = 50


@dataclass(frozen=True)
class _Row:
    id: int
    name: str
    slug: str
    path: str
    parent_id: int | None
    has_readme: bool
    has_custom_cover: bool
    edit_epoch: str
    edit_version: int
    sort_name: str


def _columns() -> tuple[Any, ...]:
    return (
        Collection.id,
        Collection.name,
        Collection.slug,
        Collection.path,
        Collection.parent_id,
        # Only whether a readme exists; the text can be large.
        func.coalesce(func.length(Collection.readme), 0) > 0,
        col(Collection.cover_selection).is_not(None),
        Collection.edit_epoch,
        Collection.edit_version,
        func.lower(Collection.name),
    )


def _encode_cursor(row: _Row) -> str:
    raw = json.dumps([row.sort_name, row.id]).encode()
    return base64.urlsafe_b64encode(raw).decode()


def _after_cursor(cursor: str | None):
    """The keyset predicate for rows after *cursor*, or ``None`` for page one."""
    if cursor is None:
        return None
    try:
        sort_name, row_id = json.loads(base64.urlsafe_b64decode(cursor.encode()))
    except (binascii.Error, ValueError, TypeError) as exc:
        raise OperationError("collection_cursor_invalid") from exc
    if not isinstance(sort_name, str) or type(row_id) is not int:
        raise OperationError("collection_cursor_invalid")
    key = func.lower(Collection.name)
    return or_(key > sort_name, and_(key == sort_name, col(Collection.id) > row_id))


def _collection_rows(
    session: SASession,
    stmt: Select[int, str, str, str, int | None, bool, bool, str, int, str],
) -> list[_Row]:
    return [_Row(*row) for row in session.execute(stmt).all()]


def _page(
    session: Session, stmt, cursor: str | None, limit: int
) -> tuple[list[_Row], str | None]:
    after = _after_cursor(cursor)
    if after is not None:
        stmt = stmt.where(after)
    rows = _collection_rows(
        session,
        stmt.order_by(func.lower(Collection.name), col(Collection.id)).limit(limit + 1),
    )
    if len(rows) > limit:
        return rows[:limit], _encode_cursor(rows[limit - 1])
    return rows, None


def _prefixes(path: str) -> list[str]:
    parts = path.split("/")
    return ["/".join(parts[: index + 1]) for index in range(len(parts))]


@dataclass(frozen=True)
class SubtreeCounts:
    models: int
    collections: int


@lru_cache(maxsize=1)
def _subtree_counts_template():
    """Immutable traversal structure; roots and current visibility are applied per read."""
    descendants = (
        sa_select(
            col(Collection.id).label("root_id"), col(Collection.id).label("below_id")
        )
        .where(col(Collection.id).in_(bindparam("count_root_ids", expanding=True)))
        .cte("descendants", recursive=True)
    )
    child = aliased(Collection)
    descendants = descendants.union_all(
        sa_select(descendants.c.root_id, col(child.id)).join(
            child, col(child.parent_id) == descendants.c.below_id
        )
    )
    page, below = aliased(Collection), aliased(Collection)
    direct = (
        sa_select(col(Model.collection_id), func.count(col(Model.id)).label("models"))
        .where(live(Model))
        .group_by(col(Model.collection_id))
        .subquery()
    )
    statement = (
        sa_select(
            col(page.path),
            func.coalesce(func.sum(direct.c.models), 0),
            func.count(col(below.id)) - 1,
        )
        .select_from(descendants)
        .join(page, col(page.id) == descendants.c.root_id)
        .join(below, col(below.id) == descendants.c.below_id)
        .outerjoin(direct, direct.c.collection_id == col(below.id))
        .where(live(below))
        .group_by(col(page.path))
    )
    return statement, below


def _subtree_counts(
    session: SASession, rows: Sequence[_Row], visible: SelectOfScalar[int]
) -> dict[str, SubtreeCounts]:
    """Count live, authorized descendants without materializing the whole tree."""
    if not rows:
        return {}
    statement, below = _subtree_counts_template()
    counts = {
        path: SubtreeCounts(models=int(models), collections=int(collections))
        for path, models, collections in session.execute(
            statement.where(col(below.id).in_(visible)),
            {"count_root_ids": [row.id for row in rows]},
        ).all()
    }
    return {row.path: counts[row.path] for row in rows}


def _child_counts(session: SASession, ids: list[int]) -> dict[int, int]:
    return dict(
        session.execute(
            sa_select(col(Collection.parent_id), func.count(col(Collection.id)))
            .where(live(Collection), col(Collection.parent_id).in_(ids))
            .group_by(col(Collection.parent_id))
        ).all()
    )


def _direct_model_counts(session: SASession, ids: list[int]) -> dict[int, int]:
    return dict(
        session.execute(
            sa_select(col(Model.collection_id), func.count(col(Model.id)))
            .where(live(Model), col(Model.collection_id).in_(ids))
            .group_by(col(Model.collection_id))
        ).all()
    )


def collection_tags(
    session: Session, ids: list[int] | SelectOfScalar[int]
) -> dict[int, list[str]]:
    """Live tag names per collection, sorted; a collection without tags is absent."""
    result: dict[int, list[str]] = {}
    rows = session.exec(
        select(CollectionTagLink.collection_id, Tag.name)
        .join(Tag, col(Tag.id) == CollectionTagLink.tag_id)
        .where(
            col(CollectionTagLink.collection_id).in_(ids),
            live(Tag),
        )
        .order_by(col(CollectionTagLink.collection_id).asc(), col(Tag.name).asc())
    ).all()
    for collection_id, tag_name in rows:
        if collection_id is not None:
            result.setdefault(collection_id, []).append(tag_name)
    return result


@lru_cache(maxsize=1)
def _label_ancestry():
    # This is immutable SQL structure only. Paths are bound at execution and
    # the caller appends its current authorization scope on every read.
    lineage = (
        sa_select(
            col(Collection.path).label("target_path"),
            col(Collection.id).label("ancestor_id"),
            col(Collection.parent_id).label("parent_id"),
        )
        .where(col(Collection.path).in_(bindparam("label_paths", expanding=True)))
        .cte("lineage", recursive=True)
    )
    parent = aliased(Collection)
    lineage = lineage.union_all(
        sa_select(lineage.c.target_path, col(parent.id), col(parent.parent_id)).join(
            parent, col(parent.id) == lineage.c.parent_id
        )
    )
    ancestor = aliased(Collection)
    return (
        sa_select(lineage.c.target_path, col(ancestor.path), col(ancestor.name))
        .select_from(lineage)
        .join(ancestor, col(ancestor.id) == lineage.c.ancestor_id)
        .where(live(ancestor)),
        col(ancestor.id),
        select(lineage.c.ancestor_id),
    )


def _labels(session: SASession, user: User, paths: Iterable[str]) -> dict[str, str]:
    """Each path's visible ancestry as names, root first: ``Parts/Brackets``.

    Follow indexed parent ids from each requested path. Ancestors above what
    the caller can see are left out, as the tree leaves them out. The query
    binds only the requested paths, however deep the tree is.
    """
    wanted = sorted(set(paths))
    if not wanted:
        return {}
    statement, ancestor_id, candidates = _label_ancestry()
    visible = rbac.accessible_candidate_collection_ids_stmt(user, candidates)
    chains: dict[str, list[tuple[str, str]]] = {}
    for path, ancestor_path, name in session.execute(
        statement.where(ancestor_id.in_(visible)), {"label_paths": wanted}
    ).all():
        chains.setdefault(path, []).append((ancestor_path, name))
    return {
        path: "/".join(
            name for _, name in sorted(chains.get(path, []), key=lambda a: len(a[0]))
        )
        for path in wanted
    }


def collection_labels(
    session: Session, user: User, paths: Iterable[str | None]
) -> dict[str, str]:
    """Labels for the collections a page of items sits in, keyed by path.

    Lets a card name its folder (``Parts/Brackets``) without the client holding
    the whole tree. Items outside any collection have no label.
    """
    return _labels(
        session,
        user,
        (path for path in paths if path is not None),
    )


def _nodes(
    session: Session,
    user: User,
    rows: Sequence[_Row],
    visible: SelectOfScalar[int],
    subtrees: dict[str, SubtreeCounts] | None = None,
) -> list[CollectionNodeRead]:
    ids = [row.id for row in rows]
    if subtrees is None:
        subtrees = _subtree_counts(session, rows, visible)
    children = _child_counts(session, ids) if ids else {}
    roles = rbac.effective_roles_for_paths(
        session, user, ((row.id, row.path) for row in rows)
    )
    tags = collection_tags(session, ids) if ids else {}
    display = _labels(session, user, (row.path for row in rows))
    return [
        CollectionNodeRead(
            id=row.id,
            name=row.name,
            slug=row.slug,
            path=row.path,
            parent_id=row.parent_id,
            model_count=subtrees[row.path].models,
            effective_role=roles[row.id],
            tags=tags.get(row.id, []),
            has_readme=row.has_readme,
            has_custom_cover=row.has_custom_cover,
            edit_epoch=row.edit_epoch,
            edit_version=row.edit_version,
            child_count=children.get(row.id, 0),
            descendant_count=subtrees[row.path].collections,
            display_path=display[row.path],
        )
        for row in rows
    ]


def children(
    session: Session,
    user: User,
    *,
    parent_id: int | None,
    cursor: str | None,
    limit: int,
) -> CollectionPage:
    """One page of a collection's children, or of the caller's roots.

    The roots are the visible collections whose parent the caller cannot see:
    the top level for an administrator, the granted collections for anyone
    else. A parent the caller cannot see is not found, whether or not it exists.
    """
    visible = rbac.accessible_collection_ids_stmt(session, user)
    stmt = sa_select(*_columns()).where(col(Collection.id).in_(visible))
    if parent_id is None:
        stmt = stmt.where(
            or_(
                col(Collection.parent_id).is_(None),
                col(Collection.parent_id).not_in(visible),
            )
        )
    else:
        parent_visible = session.exec(
            select(col(Collection.id)).where(
                col(Collection.id) == parent_id,
                col(Collection.id).in_(visible),
            )
        ).first()
        if parent_visible is None:
            raise OperationError("collection_not_found", kind=ErrorKind.NOT_FOUND)
        stmt = stmt.where(col(Collection.parent_id) == parent_id)
    rows, next_cursor = _page(session, stmt, cursor, limit)
    return CollectionPage(
        items=_nodes(session, user, rows, visible), next_cursor=next_cursor
    )


def lookup(session: Session, user: User, path: str) -> CollectionLookupRead:
    """The collection at *path* and its visible ancestors, root first."""
    visible = rbac.accessible_collection_ids_stmt(session, user)
    rows = _collection_rows(
        session,
        sa_select(*_columns())
        .where(
            col(Collection.id).in_(visible),
            col(Collection.path).in_(_prefixes(path)),
        )
        .order_by(Collection.path),
    )
    if not rows or rows[-1].path != path:
        raise OperationError("collection_not_found", kind=ErrorKind.NOT_FOUND)
    nodes = _nodes(session, user, rows, visible)
    return CollectionLookupRead(collection=nodes[-1], ancestors=nodes[:-1])


def lookup_by_id(
    session: Session, user: User, collection_id: int
) -> CollectionLookupRead:
    """Resolve one visible collection by id without loading a collection list."""
    visible = rbac.accessible_collection_ids_stmt(session, user)
    path = session.exec(
        select(Collection.path).where(
            col(Collection.id) == collection_id,
            col(Collection.id).in_(visible),
        )
    ).first()
    if path is None:
        raise OperationError("collection_not_found", kind=ErrorKind.NOT_FOUND)
    return lookup(session, user, path)


_MAX_PATH_SEGMENTS = 32


def _matches_path(needle: str, visible):
    """Match a path as addresses spell it or by the names a reader sees.

    Only names the reader may see count, so a guess never confirms the name of a
    collection above the ones shared with them.
    """
    segments = [segment.strip() for segment in needle.split("/") if segment.strip()]
    address = contains_text(col(Collection.path), needle)
    if not segments or len(segments) > _MAX_PATH_SEGMENTS:
        return address
    leaf = aliased(Collection)
    named = sa_select(col(leaf.id)).where(contains_text(col(leaf.name), segments[-1]))
    below = leaf
    for segment in reversed(segments[:-1]):
        above = aliased(Collection)
        named = named.join(above, col(above.id) == col(below.parent_id)).where(
            col(above.id).in_(visible), contains_text(col(above.name), segment)
        )
        below = above
    return or_(address, col(Collection.id).in_(named))


def search(
    session: Session,
    user: User,
    *,
    query: str,
    minimum: CollectionRole,
    cursor: str | None,
    limit: int,
) -> CollectionPage:
    """Collections whose name contains *query*, that the caller holds *minimum* on.

    A query with a slash names a path, which tells apart collections that share a
    name.

    For pickers: a destination for an upload needs ``edit``. An empty query
    pages through every such collection by name.
    """
    visible = rbac.accessible_collection_ids_stmt(session, user)
    allowed = rbac.accessible_collection_ids_stmt(session, user, minimum)
    stmt = sa_select(*_columns()).where(col(Collection.id).in_(allowed))
    needle = query.strip()
    if needle:
        stmt = stmt.where(
            _matches_path(needle, visible)
            if "/" in needle
            else contains_text(col(Collection.name), needle)
        )
    rows, next_cursor = _page(session, stmt, cursor, limit)
    return CollectionPage(
        items=_nodes(session, user, rows, visible), next_cursor=next_cursor
    )


def granted(
    session: Session,
    administrator: User,
    *,
    user_id: int,
    cursor: str | None,
    limit: int,
) -> CollectionGrantPage:
    """One page of the live collections shared directly with one person.

    The count is what the grant opens: the whole subtree when it includes
    sub-collections, otherwise the collection's own Models.
    """
    stmt = (
        sa_select(*_columns())
        .join(
            CollectionPermission,
            col(CollectionPermission.collection_id) == Collection.id,
        )
        .where(col(CollectionPermission.user_id) == user_id, live(Collection))
    )
    rows, next_cursor = _page(session, stmt, cursor, limit)
    ids = [row.id for row in rows]
    grants = {
        grant.collection_id: grant
        for grant in session.exec(
            select(CollectionPermission).where(
                col(CollectionPermission.user_id) == user_id,
                col(CollectionPermission.collection_id).in_(ids),
            )
        ).all()
    }
    visible = rbac.accessible_collection_ids_stmt(session, administrator)
    subtrees = _subtree_counts(session, rows, visible)
    direct = _direct_model_counts(session, ids)
    display = _labels(session, administrator, (row.path for row in rows))
    return CollectionGrantPage(
        items=[
            CollectionGrantRead(
                collection_id=row.id,
                name=row.name,
                display_path=display[row.path],
                role=grants[row.id].role,
                include_descendants=grants[row.id].include_descendants,
                model_count=(
                    subtrees[row.path].models
                    if grants[row.id].include_descendants
                    else direct.get(row.id, 0)
                ),
            )
            for row in rows
        ],
        next_cursor=next_cursor,
    )


def nodes_for_ids(
    session: Session,
    user: User,
    ids: list[int],
    subtrees: dict[int, SubtreeCounts],
) -> list[CollectionNodeRead]:
    """Project an already bounded page through the canonical collection read model."""
    if not ids:
        return []
    candidates = select(col(Collection.id)).where(col(Collection.id).in_(ids))
    visible = rbac.accessible_candidate_collection_ids_stmt(user, candidates)
    rows = _collection_rows(
        session, sa_select(*_columns()).where(col(Collection.id).in_(visible))
    )
    return _nodes(
        session, user, rows, visible, {row.path: subtrees[row.id] for row in rows}
    )
