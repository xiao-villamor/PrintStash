"""Collection (hierarchical) + Tag (flat) services."""

from __future__ import annotations

from typing import Callable, Iterable, List, Mapping, Optional, TypeVar

from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, SQLModel, col, select
from sqlmodel.sql.expression import SelectOfScalar

from app.core.errors import OperationError
from app.db.models import Collection, Tag
from app.db.projections import NEW_COLLECTION, content_changed
from app.db.scopes import live, trashed
from app.db.text_bounds import column_length
from app.modules.storage.storage import bounded_slug, ensure_unique_slug, slugify

_Row = TypeVar("_Row", bound=SQLModel)


def _insert_or_adopt(
    session: Session, row: _Row, winner: SelectOfScalar[_Row]
) -> tuple[_Row, bool]:
    """Insert *row*, or adopt the row a concurrent writer committed first.

    Two imports into the same new folder both miss the lookup and both insert;
    the unique index refuses the second. The savepoint keeps the caller's
    transaction usable, and the winner's row is what the loser meant to create.
    Returns the row and whether this call created it.
    """
    try:
        with session.begin_nested():
            session.add(row)
            session.flush()
    except IntegrityError:
        adopted = session.exec(winner).first()
        if adopted is None:
            raise
        return adopted, False
    return row, True


def collection_slug(name: str) -> str:
    """The slug a folder or collection name gets, within the slug column.

    A name whose slug is longer than the column keeps a prefix and a digest of
    the whole slug (``bounded_slug``), so the same name always maps to the
    same slug on every database.
    """
    return bounded_slug(slugify(name), column_length(Collection.slug))


def collection_name(name: str) -> str:
    """Return *name* when the collection name column holds it.

    255 characters is the longest folder name a POSIX, SMB or NTFS share can
    give us. Anything longer is refused rather than shortened: the name is
    what the user sees, and two folders must not end up with one name.
    """
    if len(name) > column_length(Collection.name):
        raise OperationError("collection_name_too_long")
    return name


def collection_child_path(parent_path: str | None, slug: str) -> str:
    """The materialised path of a child, refused when the tree is too deep."""
    path = f"{parent_path}/{slug}" if parent_path else slug
    if len(path) > column_length(Collection.path):
        raise OperationError("collection_path_too_long")
    return path


def tag_slug(name: str) -> str:
    """The slug a tag name gets, within the slug column."""
    return bounded_slug(slugify(name), column_length(Tag.slug))


def tag_name(name: str) -> str:
    """Return *name* when the tag name column holds it."""
    if len(name) > column_length(Tag.name):
        raise OperationError("tag_name_too_long")
    return name


def collection_path_for(raw_path: str) -> str:
    """The materialised path ``resolve_or_create_collection`` gives *raw_path*."""
    segments = [s.strip() for s in raw_path.split("/") if s.strip()]
    path = ""
    for segment in segments:
        path = collection_child_path(path or None, collection_slug(segment))
    return path


def resolve_or_create_collection(
    session: Session, raw_path: Optional[str]
) -> Optional[Collection]:
    """Resolve a path like 'Functional/Brackets' to a Collection row, creating
    any missing nodes along the way. Returns None for empty input.

    Path segments are split on '/', whitespace-trimmed, and slugified for
    `path` matching while preserving the user's casing in `name`.
    """
    if not raw_path:
        return None
    segments = [s.strip() for s in raw_path.split("/") if s.strip()]
    if not segments:
        return None
    # Refuse a tree too deep before creating any of its ancestors.
    collection_path_for(raw_path)

    parent: Optional[Collection] = None
    for name in segments:
        slug = collection_slug(name)
        path = collection_child_path(parent.path if parent else None, slug)
        at_path = select(Collection).where(Collection.path == path)
        existing = session.exec(at_path).first()
        if existing is None:
            existing, created = _insert_or_adopt(
                session,
                Collection(
                    name=collection_name(name),
                    slug=slug,
                    parent_id=parent.id if parent else None,
                    path=path,
                ),
                at_path,
            )
            if created:
                content_changed(session, NEW_COLLECTION, (existing.id,))
                session.commit()
                session.refresh(existing)
        if existing.deleted_at is not None:
            # Revive a trashed node rather than attaching models to a dead row.
            existing.deleted_at = None
            existing.deleted_by = None
            session.add(existing)
            content_changed(session, "collection", (row.id for row in (existing,)))
            session.commit()
            session.refresh(existing)
        parent = existing
    return parent


def _path_taken(
    session: Session, parent_path: str | None, *, exclude_id: int | None = None
) -> Callable[[str], bool]:
    def taken(slug: str) -> bool:
        path = collection_child_path(parent_path, slug)
        held = select(Collection.id).where(Collection.path == path)
        if exclude_id is not None:
            held = held.where(Collection.id != exclude_id)
        return session.exec(held).first() is not None

    return taken


def collection_named(
    session: Session,
    parent_id: int | None,
    name: str,
    *,
    in_trash: bool,
    exclude_id: int | None = None,
) -> Optional[Collection]:
    """The child of *parent_id* called *name*, ignoring case.

    A user creating, renaming or moving a collection clashes with a sibling of
    the same name, never with one whose different name happens to share its
    slug: every Cyrillic or CJK name slugs to ``model``. Case is folded here
    rather than in SQL because SQLite's ``lower`` folds ASCII only.
    """
    siblings = (
        select(Collection)
        .where(
            Collection.parent_id == parent_id,
            trashed(Collection) if in_trash else live(Collection),
        )
        .order_by(col(Collection.id))
    )
    if exclude_id is not None:
        siblings = siblings.where(Collection.id != exclude_id)
    folded = name.casefold()
    return next(
        (row for row in session.exec(siblings) if row.name.casefold() == folded),
        None,
    )


def free_collection_slug(
    session: Session,
    parent_path: str | None,
    name: str,
    *,
    keep: str | None = None,
    exclude_id: int | None = None,
) -> str:
    """A slug under *parent_path* that no other collection holds.

    *keep* is the slug a moved collection already has: its URL survives the
    move when nothing at the destination holds that slug. Otherwise the name's
    slug is suffixed until free. A trashed collection keeps its path reserved,
    so restoring it can never collide with a collection created meanwhile.
    """
    taken = _path_taken(session, parent_path, exclude_id=exclude_id)
    if keep is not None and not taken(keep):
        return keep
    return ensure_unique_slug(
        collection_slug(name), taken, max_length=column_length(Collection.slug)
    )


def place_collection(
    session: Session, parent: Optional[Collection], name: str
) -> Collection:
    """Give *parent* a child called *name*, the caller having found no live one.

    A trashed child of that name comes back instead of a second one beside it.
    Otherwise a new collection takes a free path, so a trashed collection with
    another name keeps its contents and path for its own restore. Flushes and
    leaves the commit to the caller.
    """
    parent_id = parent.id if parent else None
    revived = collection_named(session, parent_id, name, in_trash=True)
    if revived is not None:
        revived.deleted_at = None
        revived.deleted_by = None
        revived.name = collection_name(name)
        session.add(revived)
        content_changed(session, "collection", (revived.id,))
        session.flush()
        return revived
    parent_path = parent.path if parent else None
    slug = free_collection_slug(session, parent_path, name)
    created = Collection(
        name=collection_name(name),
        slug=slug,
        parent_id=parent_id,
        path=collection_child_path(parent_path, slug),
    )
    session.add(created)
    session.flush()
    content_changed(session, NEW_COLLECTION, (created.id,))
    return created


def resolve_or_place_collection_path(
    session: Session, raw_path: str
) -> Optional[Collection]:
    """Resolve a typed path like ``Functional/Brackets`` segment by segment.

    Each segment is the live child with that name, ignoring case, or is placed
    by :func:`place_collection`. Unlike :func:`resolve_or_create_collection`,
    two names that share a slug stay two collections. Flushes and leaves the
    commit to the caller, so a refused segment adds none of its ancestors.
    """
    segments = [s.strip() for s in raw_path.split("/") if s.strip()]
    parent: Optional[Collection] = None
    for name in segments:
        parent_id = parent.id if parent else None
        parent = collection_named(
            session, parent_id, name, in_trash=False
        ) or place_collection(session, parent, name)
    return parent


def resolve_or_create_mirrored_collection(
    session: Session, raw_path: str
) -> Optional[Collection]:
    """Mirror filesystem segments without merging names that share a slug.

    Collection paths remain URL-safe identities. A filesystem can contain both
    ``Testing`` and ``testing`` (or ``My Parts`` and ``My-Parts``), so matching
    those folders by their slug would attach their files to the same row.
    """
    segments = [segment for segment in raw_path.split("/") if segment not in ("", ".")]
    if not segments:
        return None

    parent: Optional[Collection] = None
    for name in segments:
        parent_id = parent.id if parent else None
        existing = session.exec(
            select(Collection).where(
                Collection.parent_id == parent_id, Collection.name == name
            )
        ).first()
        if existing is None:
            parent_path = parent.path if parent else None
            slug = ensure_unique_slug(
                slugify(name),
                _path_taken(session, parent_path),
                max_length=column_length(Collection.slug),
            )
            existing = Collection(
                name=collection_name(name),
                slug=slug,
                parent_id=parent_id,
                path=collection_child_path(parent_path, slug),
            )
            session.add(existing)
            content_changed(session, NEW_COLLECTION, (row.id for row in (existing,)))
            session.commit()
            session.refresh(existing)
        elif existing.deleted_at is not None:
            existing.deleted_at = None
            existing.deleted_by = None
            session.add(existing)
            content_changed(session, "collection", (row.id for row in (existing,)))
            session.commit()
            session.refresh(existing)
        parent = existing
    return parent


def resolve_or_create_collection_in_transaction(
    session: Session, raw_path: str
) -> Optional[Collection]:
    """Resolve/create a collection path without committing caller transaction."""
    segments = [s.strip() for s in raw_path.split("/") if s.strip()]
    if not segments:
        return None
    collection_path_for(raw_path)
    parent: Optional[Collection] = None
    for name in segments:
        slug = collection_slug(name)
        path = collection_child_path(parent.path if parent else None, slug)
        existing = session.exec(
            select(Collection).where(Collection.path == path, live(Collection))
        ).first()
        if existing is None:
            existing = session.exec(
                select(Collection).where(Collection.path == path, trashed(Collection))
            ).first()
        if existing is None:
            existing, created = _insert_or_adopt(
                session,
                Collection(
                    name=collection_name(name),
                    slug=slug,
                    parent_id=parent.id if parent else None,
                    path=path,
                ),
                select(Collection).where(Collection.path == path),
            )
            if created:
                content_changed(session, NEW_COLLECTION, (existing.id,))
                session.flush()
        if existing.deleted_at is not None:
            existing.deleted_at = None
            existing.deleted_by = None
            session.add(existing)
            content_changed(session, "collection", (row.id for row in (existing,)))
            session.flush()
        parent = existing
    return parent


def list_collections(session: Session) -> List[Collection]:
    return list(session.exec(select(Collection).order_by(Collection.path)).all())


def collection_descendant_paths(session: Session, root_path: str) -> List[str]:
    """Return root_path plus all descendant paths (for prefix filtering)."""
    stmt = select(Collection.path).where(
        (Collection.path == root_path) | (Collection.path.startswith(root_path + "/"))  # type: ignore[attr-defined]
    )
    return list(session.exec(stmt).all())


def subtree_totals(direct: Mapping[str, int]) -> dict[str, int]:
    """Roll per-collection counts up the tree: each path's own plus its subtree's.

    *direct* maps every collection path in the result to its own count. A path
    whose parent is absent (trashed, or outside what the caller may see) adds
    into its nearest present ancestor, exactly as a ``path/`` prefix test would.

    One pass, deepest first: every descendant path sorts after its ancestor, so
    reverse order finishes a subtree before its parent reads it. Comparing every
    path against every other took 67 s for 9k collections (#295).
    """
    totals = dict(direct)
    for path in sorted(direct, reverse=True):
        ancestor = path
        while "/" in ancestor:
            ancestor = ancestor.rsplit("/", 1)[0]
            if ancestor in totals:
                totals[ancestor] += totals[path]
                break
    return totals


def resolve_or_create_tags(session: Session, names: Iterable[str]) -> List[Tag]:
    """Map a list of tag names to Tag rows, creating any that don't exist."""
    out: List[Tag] = []
    seen: set[str] = set()
    for raw in names:
        name = raw.strip()
        if not name:
            continue
        slug = tag_slug(name)
        if slug in seen:
            continue
        seen.add(slug)
        with_slug = select(Tag).where(Tag.slug == slug)
        existing = session.exec(with_slug).first()
        if existing is None:
            existing, created = _insert_or_adopt(
                session, Tag(name=tag_name(name), slug=slug), with_slug
            )
            if created:
                session.commit()
                session.refresh(existing)
        if existing.deleted_at is not None:
            # Revive a trashed tag rather than linking a model to a dead row
            # (mirrors resolve_or_create_collection). Otherwise the link points
            # at a tag that list_tags hides via live(Tag) — a ghost tag.
            existing.deleted_at = None
            existing.deleted_by = None
            session.add(existing)
            session.commit()
            session.refresh(existing)
        out.append(existing)
    return out


def resolve_or_create_tags_in_transaction(
    session: Session, names: Iterable[str]
) -> List[Tag]:
    """Resolve live tags without committing the caller's transaction."""
    out: List[Tag] = []
    seen: set[str] = set()
    for raw in names:
        name = raw.strip()
        slug = tag_slug(name)
        if not name or not slug or slug in seen:
            continue
        seen.add(slug)
        existing = session.exec(select(Tag).where(Tag.slug == slug, live(Tag))).first()
        if existing is None:
            existing = session.exec(
                select(Tag).where(Tag.slug == slug, trashed(Tag))
            ).first()
        if existing is None:
            existing, _ = _insert_or_adopt(
                session,
                Tag(name=tag_name(name), slug=slug),
                select(Tag).where(Tag.slug == slug),
            )
        if existing.deleted_at is not None:
            existing.deleted_at = None
            existing.deleted_by = None
            session.add(existing)
            session.flush()
        out.append(existing)
    return out


def parse_tag_input(value: Optional[str]) -> List[str]:
    if not value:
        return []
    return [t.strip() for t in value.split(",") if t.strip()]


def list_tags(session: Session) -> List[Tag]:
    return list(session.exec(select(Tag).order_by(Tag.name)).all())
