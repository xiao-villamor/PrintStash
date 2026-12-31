"""Collection-level RBAC helpers."""

from __future__ import annotations

from typing import Iterable, cast

from sqlalchemy import (
    ColumnElement,
    NotNullable,
    Select,
    SQLColumnExpression,
    func,
    literal,
    or_,
    true,
)
from sqlalchemy import select as sa_select
from sqlalchemy.dialects.postgresql import insert as postgres_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import aliased
from sqlmodel import Session, col, select
from sqlmodel.sql.expression import SelectOfScalar

from app.core.errors import ErrorKind, OperationError
from app.core.time import utcnow
from app.db.models import (
    SENTINEL_MODEL_HASH,
    Collection,
    CollectionPermission,
    CollectionRole,
    Model,
    MultipartModel,
    User,
)
from app.db.scopes import live, trashed
from app.db.transactions import begin_write, rollback_on_failure

ROLE_ORDER = {
    CollectionRole.VIEW: 1,
    CollectionRole.EDIT: 2,
    CollectionRole.ADMIN: 3,
}


def role_allows(role: CollectionRole | None, minimum: CollectionRole) -> bool:
    if role is None:
        return False
    return ROLE_ORDER[role] >= ROLE_ORDER[minimum]


def effective_collection_role(
    session: Session,
    user: User,
    collection_id: int | None,
) -> CollectionRole | None:
    if user.is_superuser:
        return CollectionRole.ADMIN
    if collection_id is None:
        return None

    collection = session.get(Collection, collection_id)
    if collection is None or collection.deleted_at is not None:
        return None

    return effective_roles_for_paths(session, user, [(collection_id, collection.path)])[
        collection_id
    ]


def trashed_collection_roles(
    session: Session, user: User, collections: Iterable[Collection]
) -> dict[int, CollectionRole | None]:
    """The role *user* would hold over each trashed collection were it live.

    Grants on trashed collections stop counting everywhere else, so the
    administrator who trashed a collection would lose sight of it. Its own
    grants and those of its live ancestors decide who may restore or purge it:
    the same users who could delete it.
    """
    rows = [(int(row.id), row.path) for row in collections if row.id is not None]
    if user.is_superuser:
        return {cid: CollectionRole.ADMIN for cid, _ in rows}
    if not rows:
        return {}
    ids = [cid for cid, _ in rows]
    grants = [
        (collection_id, path, role, include_descendants)
        for collection_id, path, role, include_descendants in session.exec(
            select(
                Collection.id,
                Collection.path,
                col(CollectionPermission.role),
                CollectionPermission.include_descendants,
            )
            .join(
                CollectionPermission,
                col(CollectionPermission.collection_id) == Collection.id,
            )
            .where(
                CollectionPermission.user_id == user.id,
                or_(live(Collection), col(Collection.id).in_(ids)),
            )
        )
    ]
    roles: dict[int, CollectionRole | None] = {}
    for cid, path in rows:
        # A grant on another trashed collection says nothing about this one.
        own = {
            grant_path: (role, include)
            for grant_id, grant_path, role, include in grants
            if grant_id == cid or grant_id not in ids
        }
        roles[cid] = _role_for_path(path, own)
    return roles


def trashed_collection_ids_stmt(
    user: User, minimum: CollectionRole
) -> SelectOfScalar[int]:
    """SQL scope of the trashed collections *user* would hold *minimum* over.

    The set form of ``trashed_collection_roles`` for an ordinary account: a
    grant on the collection itself, or a recursive one on a live ancestor.
    """
    granted = aliased(Collection)
    grant = (
        select(CollectionPermission.collection_id)
        .join(granted, col(granted.id) == CollectionPermission.collection_id)
        .where(
            CollectionPermission.user_id == user.id,
            col(CollectionPermission.role).in_(
                [role for role in CollectionRole if role_allows(role, minimum)]
            ),
            or_(
                col(granted.id) == Collection.id,
                live(granted)
                & col(CollectionPermission.include_descendants)
                & (
                    func.substr(Collection.path, 1, func.length(granted.path) + 1)
                    == col(granted.path) + "/"
                ),
            ),
        )
        .exists()
    )
    return select(NotNullable(col(Collection.id))).where(trashed(Collection), grant)


def require_collection_role(
    session: Session,
    user: User,
    collection_id: int | None,
    minimum: CollectionRole,
) -> CollectionRole:
    role = effective_collection_role(session, user, collection_id)
    if role is not None and role_allows(role, minimum):
        return role
    raise OperationError("collection_permission_denied", kind=ErrorKind.FORBIDDEN)


def require_multipart_model(
    session: Session,
    user: User,
    aggregate_id: int,
    minimum: CollectionRole,
    *,
    include_trashed: bool = False,
) -> MultipartModel:
    statement = select(MultipartModel).where(MultipartModel.id == aggregate_id)
    if not include_trashed:
        statement = statement.where(live(MultipartModel))
    aggregate = session.exec(statement).first()
    if aggregate is None:
        raise OperationError("multipart_model_not_found", kind=ErrorKind.NOT_FOUND)
    require_collection_role(session, user, aggregate.collection_id, minimum)
    return aggregate


def accessible_collection_ids_stmt(
    session: Session,
    user: User,
    minimum: CollectionRole = CollectionRole.VIEW,
) -> SelectOfScalar[int]:
    """SQL scope selecting every live collection id *user* reaches at *minimum*.

    Filter reads with it as a subquery (``column.in_(stmt)``). Binding the
    materialised id set into a query instead sends one parameter per visible
    collection with every statement, which is what made a 9k-collection
    library's reads grow with the size of the tree (#295).

    Follow the indexed parent links so even a grant on every root fits in
    one query. Only grants marked recursive contribute descendants.
    """
    if user.is_superuser:
        return select(NotNullable(col(Collection.id))).where(live(Collection))

    reachable = (
        select(
            CollectionPermission.collection_id,
            CollectionPermission.include_descendants,
            Collection.path,
        )
        .join(Collection, col(Collection.id) == CollectionPermission.collection_id)
        .where(
            CollectionPermission.user_id == user.id,
            col(CollectionPermission.role).in_(
                [role for role in CollectionRole if role_allows(role, minimum)]
            ),
            live(Collection),
        )
        .cte(recursive=True)
    )
    reachable = reachable.union(
        select(Collection.id, true(), Collection.path)
        .join(reachable, col(Collection.parent_id) == reachable.c.collection_id)
        .where(
            reachable.c.include_descendants,
            func.substr(Collection.path, 1, func.length(reachable.c.path) + 1)
            == reachable.c.path + "/",
        )
    )
    return select(NotNullable(col(Collection.id))).where(
        live(Collection), col(Collection.id).in_(select(reachable.c.collection_id))
    )


def in_live_folder(folder: SQLColumnExpression[int | None]) -> ColumnElement[bool]:
    """Whether column ``folder`` names the root or a folder outside the Trash.

    Each row looks its own folder up. Listing every live folder to test a page
    against costs more than reading the page.
    """
    reached = aliased(Collection)
    return or_(
        folder.is_(None),
        select(col(reached.id))
        .where(col(reached.id) == folder, live(reached))
        .exists(),
    )


def among_live_folders(folder: SQLColumnExpression[int | None]) -> ColumnElement[bool]:
    """The answer of ``in_live_folder``, for a read that checks most of the library.

    One list serves every row, and PostgreSQL can share the rows among workers.
    """
    return or_(
        folder.is_(None), folder.in_(select(col(Collection.id)).where(live(Collection)))
    )


def live_folder_scope(
    folder: SQLColumnExpression[int | None], user: User, visible: SelectOfScalar[int]
) -> ColumnElement[bool]:
    """Restrict column ``folder`` to live folders *user* reaches.

    ``visible`` is that reader's ``accessible_collection_ids_stmt``. Only an
    administrator also reaches the root.
    """
    return in_live_folder(folder) if user.is_superuser else folder.in_(visible)


def apply_model_access[T](
    stmt: SelectOfScalar[T],
    session: Session,
    user: User,
    *,
    visible: SelectOfScalar[int] | None = None,
) -> SelectOfScalar[T]:
    """Restrict a Model query to readable collections, preserving its live/trash scope."""
    if user.is_superuser:
        return stmt
    if visible is None:
        visible = accessible_collection_ids_stmt(session, user, CollectionRole.VIEW)
    return stmt.where(col(Model.collection_id).in_(visible))


def accessible_live_model_ids_stmt(session: Session, user: User) -> SelectOfScalar[int]:
    """Keep live Model visibility in SQL so large reads never bind a list of IDs."""
    # Only unsaved Models can lack their primary key.
    stmt = select(NotNullable(col(Model.id))).where(
        live(Model), Model.hash != SENTINEL_MODEL_HASH
    )
    return apply_model_access(stmt, session, user)


def accessible_candidate_collection_ids_stmt(
    user: User, candidates: Select
) -> SelectOfScalar[int]:
    """Check a bounded set of collection IDs by walking toward their grants."""
    roots = select(col(Collection.id)).where(
        col(Collection.id).in_(candidates), live(Collection)
    )
    if user.is_superuser:
        # Collection.id is nullable before insertion, not in this SQL projection.
        return cast("SelectOfScalar[int]", roots)
    ancestors = (
        select(
            col(Collection.id).label("id"),
            col(Collection.id).label("ancestor_id"),
            col(Collection.parent_id),
            col(Collection.path),
        )
        .where(col(Collection.id).in_(roots))
        .cte(recursive=True)
    )
    parent = aliased(Collection)
    ancestors = ancestors.union_all(
        select(ancestors.c.id, col(parent.id), col(parent.parent_id), col(parent.path))
        .join(parent, col(parent.id) == ancestors.c.parent_id)
        .where(
            func.substr(ancestors.c.path, 1, func.length(col(parent.path)) + 1)
            == col(parent.path) + "/"
        )
    )
    return (
        select(ancestors.c.id)
        .join(
            CollectionPermission,
            col(CollectionPermission.collection_id) == ancestors.c.ancestor_id,
        )
        .join(Collection, col(Collection.id) == ancestors.c.ancestor_id)
        .where(
            CollectionPermission.user_id == user.id,
            live(Collection),
            or_(
                ancestors.c.id == ancestors.c.ancestor_id,
                col(CollectionPermission.include_descendants),
            ),
        )
        .distinct()
    )


def grant_all_collection_trees(
    session: Session, user_id: int, role: CollectionRole
) -> None:
    """Upsert one recursive grant per live collection tree in one write."""
    parent = aliased(Collection)
    table = CollectionPermission.metadata.tables["collection_permissions"]
    insert = (
        postgres_insert
        if session.get_bind().dialect.name == "postgresql"
        else sqlite_insert
    )
    now = utcnow()
    roots = (
        sa_select(
            literal(user_id),
            col(Collection.id),
            literal(role, type_=table.c.role.type),
            true(),
            literal(now),
            literal(now),
        )
        .outerjoin(parent, col(parent.id) == Collection.parent_id)
        .where(
            live(Collection),
            or_(col(parent.id).is_(None), trashed(parent)),
        )
    )
    statement = insert(table).from_select(
        [
            "user_id",
            "collection_id",
            "role",
            "include_descendants",
            "created_at",
            "updated_at",
        ],
        roots,
    )
    with rollback_on_failure(session):
        begin_write(session)
        session.execute(
            statement.on_conflict_do_update(
                index_elements=[table.c.user_id, table.c.collection_id],
                set_={
                    "role": statement.excluded.role,
                    "include_descendants": statement.excluded.include_descendants,
                    "updated_at": statement.excluded.updated_at,
                },
                where=or_(
                    table.c.role != statement.excluded.role,
                    ~table.c.include_descendants,
                ),
            )
        )
        session.commit()


def grant_collections(
    session: Session,
    user_id: int,
    collection_ids: Iterable[int],
    role: CollectionRole,
    *,
    include_descendants: bool,
) -> None:
    """Give one person the same access to several live collections, or to none."""
    wanted = set(collection_ids)
    with rollback_on_failure(session):
        begin_write(session)
        found = set(
            session.exec(
                select(col(Collection.id)).where(
                    live(Collection), col(Collection.id).in_(wanted)
                )
            ).all()
        )
        if found != wanted:
            raise OperationError("collection_not_found", kind=ErrorKind.NOT_FOUND)
        existing = {
            grant.collection_id: grant
            for grant in session.exec(
                select(CollectionPermission).where(
                    CollectionPermission.user_id == user_id,
                    col(CollectionPermission.collection_id).in_(wanted),
                )
            ).all()
        }
        for collection_id in sorted(wanted):
            grant = existing.get(collection_id)
            if grant is None:
                grant = CollectionPermission(
                    user_id=user_id, collection_id=collection_id, role=role
                )
            else:
                grant.role = role
                grant.updated_at = utcnow()
            grant.include_descendants = include_descendants
            session.add(grant)
        session.commit()


def accessible_collection_ids(
    session: Session,
    user: User,
    minimum: CollectionRole = CollectionRole.VIEW,
) -> set[int]:
    """Ids of every live collection *user* can reach at *minimum* or above.

    For Python-side membership checks only. Never bind the result into another
    query; filter with ``accessible_collection_ids_stmt`` as a subquery.
    """
    rows = session.exec(accessible_collection_ids_stmt(session, user, minimum)).all()
    return {int(cid) for cid in rows if cid is not None}


def effective_roles_for_collections(
    session: Session,
    user: User,
    collection_ids: Iterable[int | None],
) -> dict[int | None, CollectionRole | None]:
    """Resolve the effective role for many collections at once.

    Two queries regardless of how many ids are asked for. ``effective_collection_role``
    costs two queries *per call*, so resolving a page of rows one at a time turns
    a listing into an N+1. ``None`` maps to ``None`` (the root, which only
    superusers reach).
    """
    ids = {cid for cid in collection_ids if cid is not None}
    out: dict[int | None, CollectionRole | None] = {None: None}

    if user.is_superuser:
        out.update({cid: CollectionRole.ADMIN for cid in ids})
        out[None] = CollectionRole.ADMIN
        return out

    out.update({cid: None for cid in ids})
    if not ids:
        return out

    paths = session.exec(
        select(NotNullable(col(Collection.id)), Collection.path).where(
            col(Collection.id).in_(ids),
            live(Collection),
        )
    ).all()
    resolved = effective_roles_for_paths(
        session, user, ((int(cid), path) for cid, path in paths)
    )
    for cid, role in resolved.items():
        out[cid] = role
    return out


def effective_roles_for_paths(
    session: Session,
    user: User,
    collections: Iterable[tuple[int, str]],
) -> dict[int, CollectionRole | None]:
    """Resolve roles for live ``(id, path)`` rows the caller already loaded.

    One query (the user's grants) however many rows are passed, so a listing
    that has already read its collections does not bind their ids back into a
    second query to fetch the paths it holds.
    """
    if user.is_superuser:
        return {cid: CollectionRole.ADMIN for cid, _ in collections}

    grants = {
        path: (role, include_descendants)
        for path, role, include_descendants in session.exec(
            select(
                Collection.path,
                col(CollectionPermission.role),
                CollectionPermission.include_descendants,
            )
            .join(
                CollectionPermission,
                col(CollectionPermission.collection_id) == Collection.id,
            )
            .where(CollectionPermission.user_id == user.id, live(Collection))
        )
    }
    return {cid: _role_for_path(path, grants) for cid, path in collections}


def _role_for_path(
    path: str, grants: dict[str, tuple[CollectionRole, bool]]
) -> CollectionRole | None:
    direct = grants.get(path)
    best = direct[0] if direct is not None else None
    while "/" in path and best != CollectionRole.ADMIN:
        path = path.rsplit("/", 1)[0]
        ancestor = grants.get(path)
        if ancestor is not None and ancestor[1] and not role_allows(best, ancestor[0]):
            best = ancestor[0]
    return best


def effective_roles_for_user_collection_pairs(
    session: Session,
    user_ids: Iterable[int],
    collection_ids: Iterable[int],
) -> dict[tuple[int, int], CollectionRole]:
    """Resolve inherited collection grants for many users and targets at once."""
    users = {int(user_id) for user_id in user_ids}
    collections = {int(collection_id) for collection_id in collection_ids}
    if not users or not collections:
        return {}
    target_paths = {
        int(collection_id): path
        for collection_id, path in session.exec(
            select(NotNullable(col(Collection.id)), Collection.path).where(
                col(Collection.id).in_(collections),
                live(Collection),
            )
        ).all()
    }
    grants: dict[int, dict[str, tuple[CollectionRole, bool]]] = {}
    for user_id, path, role, include_descendants in session.exec(
        select(
            CollectionPermission.user_id,
            Collection.path,
            col(CollectionPermission.role),
            CollectionPermission.include_descendants,
        )
        .join(Collection, Collection.id == CollectionPermission.collection_id)  # type: ignore[arg-type]
        .where(
            CollectionPermission.user_id.in_(users),  # type: ignore[union-attr]
            live(Collection),
        )
    ).all():
        grants.setdefault(int(user_id), {})[path] = (role, include_descendants)

    result: dict[tuple[int, int], CollectionRole] = {}
    for user_id, user_grants in grants.items():
        for collection_id, path in target_paths.items():
            best = _role_for_path(path, user_grants)
            if best is not None:
                result[(user_id, collection_id)] = best
    return result


def require_model_collection_role(
    session: Session,
    user: User,
    collection_id: int | None,
    minimum: CollectionRole,
) -> CollectionRole:
    if collection_id is None and not user.is_superuser:
        raise OperationError("root_collection_admin_required", kind=ErrorKind.FORBIDDEN)
    return require_collection_role(session, user, collection_id, minimum)
