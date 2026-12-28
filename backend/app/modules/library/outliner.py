"""Page the sidebar's collections and lightweight leaves without library-wide caps."""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
from dataclasses import dataclass
from enum import Enum
from functools import lru_cache
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import (
    Select,
    and_,
    bindparam,
    case,
    func,
    literal,
    or_,
    select,
    tuple_,
    union_all,
)
from sqlalchemy.orm import aliased
from sqlmodel import Session, col

from app.core.errors import ErrorKind, OperationError
from app.db.models import (
    SENTINEL_MODEL_HASH,
    Collection,
    Model,
    MultipartModel,
    MultipartModelChoice,
    MultipartModelStar,
    MultipartModelTagLink,
    Tag,
    User,
)
from app.db.scopes import live
from app.db.text_search import contains_text
from app.modules.identity import rbac
from app.modules.library import collection_tree
from app.modules.library.model_views.filters import _filtered_stmt
from app.modules.library.model_views.outliner import (
    entry_response,
    match_response,
)
from app.modules.library.model_views.set_members import belongs_to, offered_choice
from app.schemas.models import ModelFilters
from app.schemas.outliner import (
    OutlinerCollection,
    OutlinerCollectionLevel,
    OutlinerCollectionPage,
    OutlinerEntryLevel,
    OutlinerEntryPage,
    OutlinerKind,
    OutlinerQuery,
    OutlinerRestoreQuery,
    OutlinerRestoreRead,
    OutlinerSearchPage,
    OutlinerView,
)


class Scope(str, Enum):
    COLLECTIONS = "collections"
    ENTRIES = "entries"
    SEARCH = "search"


_FOLDER_LOCAL_VIEWS = frozenset({OutlinerView.ALL, OutlinerView.GROUPED})
"""Views whose rows in one folder never depend on what another folder holds."""


class Cursor(BaseModel):
    model_config = ConfigDict(extra="forbid")
    version: Literal[1] = 1
    key: str
    name: str
    kind: OutlinerKind
    id: int = Field(gt=0, strict=True)


def _key(user: User, query: OutlinerQuery, scope: Scope) -> str:
    data = query.model_dump(mode="json", exclude={"cursor", "limit", "reveal_id"})
    for key, value in data.items():
        if isinstance(value, list):
            data[key] = sorted(set(value))
    raw = json.dumps([user.id, scope.value, data], sort_keys=True).encode()
    return hashlib.sha256(raw).hexdigest()


def _page(session: Session, statement: Select, source, query: OutlinerQuery, key: str):
    if query.cursor is not None:
        try:
            cursor = Cursor.model_validate_json(
                base64.b64decode(query.cursor, altchars=b"-_", validate=True)
            )
        except (ValueError, binascii.Error, ValidationError) as exc:
            raise OperationError("outliner_cursor_invalid") from exc
        if cursor.key != key:
            raise OperationError("outliner_cursor_invalid")
        statement = statement.where(
            tuple_(source.c.sort_name, source.c.kind, source.c.id)
            > tuple_(
                literal(cursor.name), literal(cursor.kind.value), literal(cursor.id)
            )
        )
    rows = list(
        session.execute(
            statement.order_by(source.c.sort_name, source.c.kind, source.c.id).limit(
                query.limit + 1
            )
        ).all()
    )
    return _page_result(rows, query.limit, key)


def _page_result(rows, limit: int, key: str):
    """Both ordinary reads and restoration issue interchangeable cursors."""
    next_cursor = None
    if len(rows) > limit:
        rows = rows[:limit]
        last = rows[-1]
        token = Cursor(
            key=key, name=last.sort_name, kind=OutlinerKind(last.kind), id=last.id
        )
        next_cursor = base64.urlsafe_b64encode(
            token.model_dump_json().encode()
        ).decode()
    return rows, next_cursor


def _visible(session: Session, user: User):
    return rbac.accessible_collection_ids_stmt(session, user)


def _require_parent(session: Session, user: User, parent: int | None) -> None:
    if (
        parent is not None
        and session.execute(
            select(col(Collection.id)).where(
                col(Collection.id) == parent,
                col(Collection.id).in_(_visible(session, user)),
            )
        ).first()
        is None
    ):
        raise OperationError("collection_not_found", kind=ErrorKind.NOT_FOUND)


def _columns(entity, kind: OutlinerKind, *, counts_only: bool):
    if counts_only:
        return (entity.collection_id.label("collection_id"),)
    return (
        entity.id.label("id"),
        entity.name.label("name"),
        entity.collection_id.label("collection_id"),
        literal(kind.value).label("kind"),
        func.lower(entity.name).label("sort_name"),
        entity.edit_version.label("edit_version"),
        entity.edit_epoch.label("edit_epoch"),
    )


def _with_wanted_labels(sets: Select, user: User, query: OutlinerQuery):
    """Keep the sets with the wanted tags and star."""
    for tag in query.tag:
        sets = sets.where(
            col(MultipartModel.id).in_(
                select(col(MultipartModelTagLink.multipart_model_id))
                .join(Tag, col(Tag.id) == col(MultipartModelTagLink.tag_id))
                .where(col(Tag.slug) == tag, live(Tag))
            )
        )
    if query.favorites:
        sets = sets.where(
            col(MultipartModel.id).in_(
                select(col(MultipartModelStar.multipart_model_id)).where(
                    col(MultipartModelStar.user_id) == user.id
                )
            )
        )
    return sets


def _wanted_sets(user: User, query: OutlinerQuery):
    """Live sets with the wanted tags and star, in any folder."""
    return _with_wanted_labels(
        select(MultipartModel).where(live(MultipartModel)), user, query
    )


def _filed_with_its_set(user: User, query: OutlinerQuery):
    """Whether a Model shares a folder with a listed set that holds it.

    A folder's own rows stand beside that set there. Whoever reaches the Model
    reaches the set, so neither access nor the Trash needs another check.
    """
    return belongs_to(
        _wanted_sets(user, query).where(
            col(MultipartModel.collection_id).is_not_distinct_from(
                col(Model.collection_id)
            )
        )
    )


def _entries(
    session: Session,
    user: User,
    query: OutlinerQuery,
    *,
    searching: bool = False,
    counts_only: bool = False,
    direct: bool = False,
    visible=None,
):
    if visible is None:
        visible = _visible(session, user)
    allowed_multipart = select(col(MultipartModel.id)).where(
        live(MultipartModel),
        or_(
            col(MultipartModel.collection_id).is_(None)
            if user.is_superuser
            else literal(False),
            col(MultipartModel.collection_id).in_(visible),
        ),
    )
    membership = (
        select(col(MultipartModelChoice.id))
        .where(
            col(MultipartModelChoice.model_id) == col(Model.id),
            col(MultipartModelChoice.multipart_model_id).in_(allowed_multipart),
        )
        .exists()
    )
    models = _filtered_stmt(
        session, user, query.filters(), visible=visible
    ).with_only_columns(*_columns(Model, OutlinerKind.MODEL, counts_only=counts_only))
    # The canonical model predicate already scopes non-admins to live folders.
    # Administrators also need to exclude entries inside a trashed folder.
    if user.is_superuser:
        models = models.where(
            or_(
                col(Model.collection_id).is_(None),
                col(Model.collection_id).in_(visible),
            )
        )
    if query.view == OutlinerView.MULTIPART:
        models = models.where(literal(False))
    elif query.view == OutlinerView.COMPONENTS:
        models = models.where(membership)
    elif query.view == OutlinerView.ORGANIZED and not searching:
        models = models.where(~membership)
    elif (
        query.view == OutlinerView.GROUPED
        and not searching
        and (direct or not counts_only)
    ):
        models = models.where(~_filed_with_its_set(user, query))
    multipart = select(
        *_columns(MultipartModel, OutlinerKind.MULTIPART, counts_only=counts_only)
    ).where(col(MultipartModel.id).in_(allowed_multipart))
    if query.view == OutlinerView.COMPONENTS:
        multipart = multipart.where(literal(False))
    multipart = _with_wanted_labels(multipart, user, query)
    if direct:
        models = models.where(col(Model.collection_id) == query.collection_id)
        multipart = multipart.where(
            col(MultipartModel.collection_id) == query.collection_id
        )
    return union_all(models, multipart).cte("outliner_entries")


def _counts(entries):
    direct = (
        select(entries.c.collection_id.label("id"), func.count().label("count"))
        .group_by(entries.c.collection_id)
        .cte("outliner_direct")
    )
    ancestry = (
        select(direct.c.id, direct.c.count)
        .where(direct.c.id.is_not(None))
        .cte("outliner_ancestry", recursive=True)
    )
    parent = aliased(Collection)
    ancestry = ancestry.union_all(
        select(col(parent.parent_id), ancestry.c.count)
        .join(parent, col(parent.id) == ancestry.c.id)
        .where(col(parent.parent_id).is_not(None), live(parent))
    )
    subtree = (
        select(ancestry.c.id, func.sum(ancestry.c.count).label("count"))
        .group_by(ancestry.c.id)
        .cte("outliner_subtree")
    )
    return direct, subtree


def _filtered(query: OutlinerQuery) -> bool:
    return query.filters() != ModelFilters()


def _folders(
    session: Session, user: User, query: OutlinerQuery, entries, *, visible=None
):
    if visible is None:
        visible = _visible(session, user)
    folders = select(col(Collection.id)).where(col(Collection.id).in_(visible))
    if _filtered(query):
        # Empty folders remain navigable without filters; ancestry is needed
        # only to keep branches containing matching descendants.
        _, subtree = _counts(entries)
        folders = folders.where(
            col(Collection.id).in_(select(subtree.c.id).where(subtree.c.count > 0))
        )
    return folders


def _all_direct_counts(visible, *, include_unfiled: bool):
    """Aggregate unfiltered rows before composing Models and Multipart Models."""

    def allowed(column):
        return (
            or_(column.in_(visible), column.is_(None))
            if include_unfiled
            else column.in_(visible)
        )

    models = (
        select(
            col(Model.collection_id).label("id"),
            func.sum(case((col(Model.hash) != SENTINEL_MODEL_HASH, 1), else_=0)).label(
                "count"
            ),
            func.count().label("models"),
        )
        .where(live(Model), allowed(col(Model.collection_id)))
        .group_by(col(Model.collection_id))
    )
    multipart = (
        select(
            col(MultipartModel.collection_id).label("id"),
            func.count().label("count"),
            literal(0).label("models"),
        )
        .where(live(MultipartModel), allowed(col(MultipartModel.collection_id)))
        .group_by(col(MultipartModel.collection_id))
    )
    combined = union_all(models, multipart).subquery()
    return (
        select(
            combined.c.id,
            func.sum(combined.c.count).label("count"),
            func.sum(combined.c.models).label("models"),
        )
        .group_by(combined.c.id)
        .cte("page_direct")
    )


@lru_cache(maxsize=1)
def _page_descendants():
    """Reuse only the traversal shape, with bounded page roots bound at execution."""
    descendants = (
        select(col(Collection.id).label("root"), col(Collection.id).label("id"))
        .where(col(Collection.id).in_(bindparam("page_count_root_ids", expanding=True)))
        .cte("page_descendants", recursive=True)
    )
    child = aliased(Collection)
    descendants = descendants.union_all(
        select(descendants.c.root, col(child.id)).join(
            child, col(child.parent_id) == descendants.c.id
        )
    )
    return descendants


def _page_count_query(
    entries, eligible, visible, ids, parent_id, *, unfiltered_counts=None
):
    descendants = _page_descendants()
    direct = (
        unfiltered_counts
        if unfiltered_counts is not None
        else (
            select(entries.c.collection_id.label("id"), func.count().label("count"))
            .group_by(entries.c.collection_id)
            .cte("page_direct")
        )
    )
    totals_source = descendants.outerjoin(direct, direct.c.id == descendants.c.id)
    if unfiltered_counts is None:
        raw = (
            select(col(Model.collection_id).label("id"), func.count().label("count"))
            .where(live(Model))
            .group_by(col(Model.collection_id))
            .subquery()
        )
        totals_source = totals_source.outerjoin(raw, raw.c.id == descendants.c.id)
        model_count = raw.c.count
    else:
        # The unfiltered aggregate already contains the raw Model count. Joining
        # it again repeats the same lookup for every descendant in the page.
        model_count = direct.c.models
    totals = (
        select(
            descendants.c.root,
            func.sum(direct.c.count).label("count"),
            func.coalesce(func.sum(model_count), 0).label("models"),
            (func.count() - 1).label("folders"),
        )
        .select_from(totals_source)
        .where(descendants.c.id.in_(visible))
        .group_by(descendants.c.root)
        .subquery()
    )
    children = (
        select(col(Collection.parent_id).label("id"), func.count().label("count"))
        .where(col(Collection.parent_id).in_(ids), col(Collection.id).in_(eligible))
        .group_by(col(Collection.parent_id))
        .subquery()
    )
    return (
        select(
            col(Collection.id),
            func.coalesce(direct.c.count, 0).label("direct"),
            func.coalesce(totals.c.count, 0).label("total"),
            func.coalesce(children.c.count, 0).label("children"),
            totals.c.models,
            totals.c.folders,
            func.coalesce(
                select(direct.c.count)
                .where(direct.c.id == parent_id)
                .scalar_subquery(),
                0,
            ).label("parent_direct"),
        )
        .outerjoin(direct, direct.c.id == col(Collection.id))
        .outerjoin(totals, totals.c.root == col(Collection.id))
        .outerjoin(children, children.c.id == col(Collection.id))
        .where(col(Collection.id).in_(ids))
    )


@lru_cache(maxsize=1)
def _administrator_restore_counts():
    """Unfiltered administrator query structure, never rows or permission decisions."""
    visible = select(col(Collection.id)).where(live(Collection))
    return _page_count_query(
        None,
        visible,
        visible,
        bindparam("page_count_root_ids", expanding=True),
        None,
        unfiltered_counts=_all_direct_counts(visible, include_unfiled=True),
    )


def _page_counts(
    session: Session,
    entries,
    eligible,
    visible,
    ids: list[int],
    parent_id: int | None,
    *,
    unfiltered_counts=None,
):
    """Walk only returned branches and apply the current request's scope."""
    if not ids:
        return {}
    statement = _page_count_query(
        entries, eligible, visible, ids, parent_id, unfiltered_counts=unfiltered_counts
    )
    return {
        row.id: row for row in session.execute(statement, {"page_count_root_ids": ids})
    }


@dataclass(frozen=True)
class _FolderCounts:
    direct: int
    total: int
    children: int
    models: int
    folders: int
    parent_direct: int


@dataclass(frozen=True)
class _SetMemberCounts:
    direct: dict[int | None, int]
    subtree: dict[int, int]


def _set_member_counts(
    session: Session,
    user: User,
    query: OutlinerQuery,
    visible,
    ids: list[int],
    parent_id: int | None,
) -> _SetMemberCounts:
    """Count the Models the grouped view shows through a set, never the rest.

    Read from the choices of the listed sets, so the count costs what the sets
    hold and a library without sets pays nothing. A folder shows its own set
    beside its own Models; a branch also covers a set filed elsewhere in it.
    ADR 0019 records why the Trash is tested only after the Models are found.
    """

    def reached(folder):
        return (
            or_(folder.is_(None), folder.in_(visible))
            if user.is_superuser
            else folder.in_(visible)
        )

    set_folder = col(MultipartModel.collection_id)
    held = (
        _wanted_sets(user, query)
        .select_from(MultipartModel)
        .join(
            MultipartModelChoice,
            col(MultipartModelChoice.multipart_model_id) == col(MultipartModel.id),
        )
        .join(Model, col(Model.id) == col(MultipartModelChoice.model_id))
        .where(reached(set_folder), offered_choice())
        .with_only_columns(
            col(Model.id).label("model_id"),
            col(Model.collection_id).label("folder_id"),
            col(Model.deleted_at).label("deleted_at"),
            set_folder.label("set_folder_id"),
        )
        .cte("held_models")
        .prefix_with("MATERIALIZED")
    )
    listed = select(held.c.model_id, held.c.folder_id, held.c.set_folder_id).where(
        live(held.c), reached(held.c.folder_id)
    )
    if _filtered(query):
        matching = _filtered_stmt(session, user, query.filters(), visible=visible)
        listed = listed.where(
            held.c.model_id.in_(matching.with_only_columns(col(Model.id)))
        )
    members = listed.cte("set_members").prefix_with("MATERIALIZED")
    hidden = func.count(members.c.model_id.distinct())
    beside_the_set = members.c.folder_id.is_not_distinct_from(members.c.set_folder_id)
    direct = (
        select(members.c.folder_id, literal(True), hidden)
        .where(
            beside_the_set,
            or_(
                members.c.folder_id.in_(ids),
                members.c.folder_id.is_not_distinct_from(parent_id),
            ),
        )
        .group_by(members.c.folder_id)
    )
    descendants = _page_descendants()
    set_descendants = descendants.alias("set_descendants")
    branches = (
        select(descendants.c.root, literal(False), hidden)
        .join(members, members.c.folder_id == descendants.c.id)
        .join(
            set_descendants,
            and_(
                set_descendants.c.root == descendants.c.root,
                set_descendants.c.id == members.c.set_folder_id,
            ),
        )
        .group_by(descendants.c.root)
    )
    found = _SetMemberCounts({}, {})
    for folder_id, is_direct, count in session.execute(
        union_all(direct, branches), {"page_count_root_ids": ids}
    ):
        (found.direct if is_direct else found.subtree)[folder_id] = count
    return found


def _grouped_counts(
    counts, hidden: _SetMemberCounts, parent_id: int | None
) -> dict[int, _FolderCounts]:
    """Everything's counts, less the Models shown through their set."""
    return {
        folder_id: _FolderCounts(
            direct=row.direct - hidden.direct.get(folder_id, 0),
            total=row.total - hidden.subtree.get(folder_id, 0),
            children=row.children,
            models=row.models,
            folders=row.folders,
            parent_direct=row.parent_direct - hidden.direct.get(parent_id, 0),
        )
        for folder_id, row in counts.items()
    }


def collections(
    session: Session, user: User, query: OutlinerQuery
) -> OutlinerCollectionPage:
    _require_parent(session, user, query.parent_id)
    scope = _visible(session, user).cte("outliner_visible")
    visible = select(scope.c.id)
    entries = _entries(session, user, query, counts_only=True, visible=visible)
    eligible = _folders(session, user, query, entries, visible=visible)
    source = select(
        col(Collection.id),
        col(Collection.name),
        func.lower(col(Collection.name)).label("sort_name"),
        literal(OutlinerKind.COLLECTION.value).label("kind"),
    ).where(col(Collection.id).in_(eligible))
    if query.parent_id is None:
        source = source.where(
            or_(
                col(Collection.parent_id).is_(None),
                col(Collection.parent_id).not_in(visible),
            )
        )
    else:
        source = source.where(col(Collection.parent_id) == query.parent_id)
    source = source.subquery()
    rows, cursor = _page(
        session, select(source), source, query, _key(user, query, Scope.COLLECTIONS)
    )
    revealed = None
    if query.reveal_id is not None:
        revealed = session.execute(
            select(source).where(source.c.id == query.reveal_id)
        ).first()
    all_rows = rows + (
        [revealed]
        if revealed is not None and revealed.id not in {row.id for row in rows}
        else []
    )
    ids = [row.id for row in all_rows]
    counts = _page_counts(
        session,
        entries,
        eligible,
        visible,
        ids,
        query.parent_id,
        unfiltered_counts=_all_direct_counts(visible, include_unfiled=user.is_superuser)
        if query.view in _FOLDER_LOCAL_VIEWS and not _filtered(query)
        else None,
    )
    if query.view == OutlinerView.GROUPED:
        hidden = _set_member_counts(session, user, query, visible, ids, query.parent_id)
        counts = _grouped_counts(counts, hidden, query.parent_id)
    nodes = collection_tree.nodes_for_ids(
        session,
        user,
        ids,
        {
            id: collection_tree.SubtreeCounts(
                models=int(row.models), collections=int(row.folders)
            )
            for id, row in counts.items()
        },
    )
    by_id = {node.id: node for node in nodes}
    projected = {
        row.id: OutlinerCollection(
            **by_id[row.id].model_dump(),
            direct_entry_count=counts[row.id].direct,
            subtree_entry_count=counts[row.id].total,
            visible_child_count=counts[row.id].children,
        )
        for row in all_rows
    }
    if ids:
        parent_count = counts[ids[0]].parent_direct
    else:
        parent_entries = _entries(
            session,
            user,
            query.model_copy(update={"collection_id": query.parent_id}),
            counts_only=True,
            direct=True,
        )
        parent_count = session.execute(
            select(func.count()).select_from(parent_entries)
        ).scalar_one()
    return OutlinerCollectionPage(
        items=[projected[row.id] for row in rows],
        next_cursor=cursor,
        parent_direct_entry_count=parent_count,
        revealed=projected[revealed.id] if revealed is not None else None,
    )


def _entry_rows(session: Session, user: User, query: OutlinerQuery, *, searching: bool):
    entries = _entries(session, user, query, searching=searching)
    source = select(entries)
    if searching:
        assert query.q is not None
        needle = query.q.strip()
        source = source.where(contains_text(entries.c.name, needle))
        folder_ids = _folders(session, user, query, entries)
        folders = select(
            col(Collection.id),
            col(Collection.name),
            col(Collection.id).label("collection_id"),
            literal(OutlinerKind.COLLECTION.value).label("kind"),
            func.lower(col(Collection.name)).label("sort_name"),
            literal(None).label("edit_version"),
            literal(None).label("edit_epoch"),
        ).where(
            col(Collection.id).in_(folder_ids),
            contains_text(col(Collection.name), needle),
        )
        source = union_all(source, folders)
    else:
        _require_parent(session, user, query.collection_id)
        source = source.where(entries.c.collection_id == query.collection_id)
    source = source.subquery()
    statement = select(source, col(Collection.path).label("collection")).outerjoin(
        Collection, col(Collection.id) == source.c.collection_id
    )
    scope = Scope.SEARCH if searching else Scope.ENTRIES
    rows, cursor = _page(session, statement, source, query, _key(user, query, scope))
    labels = collection_tree.collection_labels(
        session, user, (row.collection for row in rows if row.collection is not None)
    )
    return [match_response(row, labels) for row in rows], cursor


def entries(session: Session, user: User, query: OutlinerQuery) -> OutlinerEntryPage:
    rows, cursor = _entry_rows(session, user, query, searching=False)
    return OutlinerEntryPage.model_validate({"items": rows, "next_cursor": cursor})


def search(session: Session, user: User, query: OutlinerQuery) -> OutlinerSearchPage:
    rows, cursor = _entry_rows(session, user, query, searching=True)
    return OutlinerSearchPage(items=rows, next_cursor=cursor)


def restore(
    session: Session, user: User, request: OutlinerRestoreQuery
) -> OutlinerRestoreRead:
    """First pages for known open branches, with shared predicates and projection.

    Window limits apply per parent before any nodes are projected. Missing or
    newly inaccessible paths from session storage are ignored, never revealed.
    No cache of user-dependent server data survives the request.
    """
    query = OutlinerQuery.model_validate(
        request.model_dump(exclude={"expanded_paths", "selected_path"})
    )
    scope = _visible(session, user).cte("restore_visible")
    visible = select(scope.c.id)
    wanted = set(request.expanded_paths)
    lineage = (
        set(ancestor for ancestor in collection_tree._prefixes(request.selected_path))
        if request.selected_path
        else set()
    )
    paths = wanted | lineage
    candidates = select(col(Collection.id)).where(col(Collection.path).in_(paths))
    visible_candidates = rbac.accessible_candidate_collection_ids_stmt(user, candidates)
    known = list(
        session.execute(
            select(col(Collection.id), col(Collection.path), col(Collection.parent_id))
            .where(col(Collection.id).in_(visible_candidates))
            .order_by(col(Collection.path))
        ).all()
    )
    parents: list[int | None] = [None, *(row.id for row in known if row.path in wanted)]
    parent_ids = [id for id in parents if id is not None]
    reveals = {
        row.parent_id if row.parent_id in {node.id for node in known} else None: row.id
        for row in known
        if row.path in lineage
    }
    # Aggregates materialize only collection IDs, never names or edit tokens for
    # every Model in the library. Rich rows are needed only for the entry pages.
    entries = _entries(session, user, query, counts_only=True, visible=visible)
    eligible = _folders(session, user, query, entries, visible=visible)
    # Known parents are authorized already. Classify the bounded returned
    # branches with their IDs; do not recompute the entire permission scope in
    # each CASE expression for every collection in the library.
    parent_scope = case(
        (col(Collection.parent_id).in_(parent_ids), col(Collection.parent_id)),
        else_=None,
    )
    source = (
        select(
            col(Collection.id),
            col(Collection.name),
            func.lower(col(Collection.name)).label("sort_name"),
            literal(OutlinerKind.COLLECTION.value).label("kind"),
            parent_scope.label("scope"),
        )
        .where(
            col(Collection.id).in_(eligible),
            or_(
                col(Collection.parent_id).in_(parent_ids),
                col(Collection.parent_id).is_(None),
                col(Collection.parent_id).not_in(visible),
            ),
        )
        .subquery()
    )
    ranked = select(
        source,
        func.row_number()
        .over(
            partition_by=source.c.scope,
            order_by=(source.c.sort_name, source.c.kind, source.c.id),
        )
        .label("position"),
    ).subquery()
    rows = list(
        session.execute(
            select(ranked)
            .where(
                or_(
                    ranked.c.position <= query.limit + 1,
                    ranked.c.id.in_(reveals.values()),
                )
            )
            .order_by(ranked.c.scope, ranked.c.position)
        ).all()
    )
    siblings = {parent: [] for parent in parents}
    revealed = {}
    for row in rows:
        if row.id == reveals.get(row.scope):
            revealed[row.scope] = row
        if row.position <= query.limit + 1:
            siblings[row.scope].append(row)
    pages = {
        parent: _page_result(
            siblings[parent],
            query.limit,
            _key(
                user, query.model_copy(update={"parent_id": parent}), Scope.COLLECTIONS
            ),
        )
        for parent in parents
    }
    node_ids = sorted(
        {row.id for rows, _ in pages.values() for row in rows}
        | {row.id for row in revealed.values()}
        | set(parent_ids)
    )
    if user.is_superuser and query.view in _FOLDER_LOCAL_VIEWS and not _filtered(query):
        counts = (
            {
                row.id: row
                for row in session.execute(
                    _administrator_restore_counts(), {"page_count_root_ids": node_ids}
                )
            }
            if node_ids
            else {}
        )
    else:
        counts = _page_counts(
            session,
            entries,
            eligible,
            visible,
            node_ids,
            None,
            unfiltered_counts=_all_direct_counts(
                visible, include_unfiled=user.is_superuser
            )
            if query.view in _FOLDER_LOCAL_VIEWS and not _filtered(query)
            else None,
        )
    if query.view == OutlinerView.GROUPED:
        hidden = _set_member_counts(session, user, query, visible, node_ids, None)
        counts = _grouped_counts(counts, hidden, None)
    nodes = collection_tree.nodes_for_ids(
        session,
        user,
        node_ids,
        {
            id: collection_tree.SubtreeCounts(
                models=int(row.models), collections=int(row.folders)
            )
            for id, row in counts.items()
        },
    )
    projected = {
        node.id: OutlinerCollection(
            **node.model_dump(),
            direct_entry_count=counts[node.id].direct,
            subtree_entry_count=counts[node.id].total,
            visible_child_count=counts[node.id].children,
        )
        for node in nodes
    }
    # The page aggregate already includes the authorized root count. Only a
    # library without returned folders needs a separate read for unfiled entries.
    root_count = (
        next(iter(counts.values())).parent_direct
        if counts
        else session.execute(
            select(func.count()).select_from(
                _entries(
                    session,
                    user,
                    query,
                    counts_only=True,
                    direct=True,
                    visible=visible,
                )
            )
        ).scalar_one()
    )
    collection_levels = [
        OutlinerCollectionLevel(
            parent_id=parent,
            page=OutlinerCollectionPage(
                items=[projected[row.id] for row in pages[parent][0]],
                next_cursor=pages[parent][1],
                parent_direct_entry_count=root_count
                if parent is None
                else counts[parent].direct,
                revealed=projected[revealed[parent].id] if parent in revealed else None,
            ),
        )
        for parent in parents
    ]
    if query.view in _FOLDER_LOCAL_VIEWS:
        candidates = select(col(Collection.id)).where(
            col(Collection.id).in_(parent_ids)
        )
        visible = rbac.accessible_candidate_collection_ids_stmt(user, candidates)
    entries = _entries(session, user, query, visible=visible)
    entry_source = (
        select(
            entries,
            func.row_number()
            .over(
                partition_by=entries.c.collection_id,
                order_by=(entries.c.sort_name, entries.c.kind, entries.c.id),
            )
            .label("position"),
        )
        .where(
            or_(
                entries.c.collection_id.is_(None),
                entries.c.collection_id.in_(parent_ids),
            )
        )
        .subquery()
    )
    entry_rows = list(
        session.execute(
            select(entry_source, col(Collection.path).label("collection"))
            .outerjoin(Collection, col(Collection.id) == entry_source.c.collection_id)
            .where(entry_source.c.position <= query.limit + 1)
            .order_by(entry_source.c.collection_id, entry_source.c.position)
        ).all()
    )
    # Every entry belongs to one of the authorized, already projected parents.
    # Reuse that request-local ancestry instead of traversing the tree again.
    labels = {node.path: node.display_path for node in nodes}
    leaves = {parent: [] for parent in parents}
    for row in entry_rows:
        leaves[row.collection_id].append(row)
    entry_levels = []
    for parent in parents:
        items, cursor = _page_result(
            leaves[parent],
            query.limit,
            _key(
                user, query.model_copy(update={"collection_id": parent}), Scope.ENTRIES
            ),
        )
        entry_levels.append(
            OutlinerEntryLevel(
                collection_id=parent,
                page=OutlinerEntryPage(
                    items=[entry_response(row, labels) for row in items],
                    next_cursor=cursor,
                ),
            )
        )
    return OutlinerRestoreRead(collections=collection_levels, entries=entry_levels)
