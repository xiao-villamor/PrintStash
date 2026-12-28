"""Collection (hierarchical) + Tag (flat) services."""

from __future__ import annotations

import re
import unicodedata
from typing import Callable, Iterable, List, Mapping, Optional

from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, col, select

from app.core.errors import ErrorKind, OperationError
from app.db.models import Collection, Tag
from app.db.projections import NEW_COLLECTION, content_changed
from app.db.scopes import live, trashed
from app.db.stored_ids import stored_id
from app.db.text_bounds import column_length
from app.modules.storage.storage import bounded_slug, ensure_unique_slug, slugify

_TAG_SEPARATORS = re.compile(r"[\s,_-]+")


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


def _segments(raw_path: str | None) -> list[str]:
    return [s.strip() for s in (raw_path or "").split("/") if s.strip()]


def has_collection_name(raw_path: str) -> bool:
    return bool(_segments(raw_path))


def _child_for_segment(
    session: Session, parent: Optional[Collection], segment: str
) -> Optional[Collection]:
    """The live child of *parent* that one segment of a collection path names.

    A collection path arrives in two spellings: the Library sends a
    collection's own path (``workshop/model-2``), and imports and API clients
    send names (``Workshop/工具``). A segment equal to a child's slug is the
    former, so it names that child exactly. Otherwise the segment is a name,
    matched ignoring case. Slugifying the segment instead would merge distinct
    names that share a slug: every Cyrillic or CJK name slugs to ``model``.
    """
    parent_id = parent.id if parent else None
    by_slug = session.exec(
        select(Collection).where(
            Collection.parent_id == parent_id,
            Collection.slug == segment,
            live(Collection),
        )
    ).first()
    return by_slug or collection_named(session, parent_id, segment, in_trash=False)


def find_collection(session: Session, raw_path: str | None) -> Optional[Collection]:
    """The live collection a collection path names, without creating any.

    Segments resolve as in :func:`resolve_or_create_collection`, so a lookup
    finds exactly what an import with the same path files into.
    """
    segments = _segments(raw_path)
    parent: Optional[Collection] = None
    for segment in segments:
        parent = _child_for_segment(session, parent, segment)
        if parent is None:
            return None
    return parent


def resolve_or_create_collection_in_transaction(
    session: Session, raw_path: str | None
) -> Optional[Collection]:
    """Resolve a collection path, placing each missing segment by name.

    Returns None when the path has no segments. Flushes and leaves the commit
    to the caller. A tree too deep is refused before any of its ancestors is
    placed: a free path is never shorter than the slugs of its names.
    """
    segments = _segments(raw_path)
    if not segments:
        return None
    shortest = ""
    for segment in segments:
        shortest = collection_child_path(shortest or None, collection_slug(segment))
    parent: Optional[Collection] = None
    for segment in segments:
        parent = _child_for_segment(session, parent, segment) or place_collection(
            session, parent, segment
        )
    return parent


def resolve_or_create_collection(
    session: Session, raw_path: str | None
) -> Optional[Collection]:
    """Resolve a collection path like ``Functional/Brackets`` and commit.

    Missing segments are created with the typed casing as their name, and a
    trashed segment of that name is revived rather than filed into while dead.
    """
    collection = resolve_or_create_collection_in_transaction(session, raw_path)
    if collection is not None:
        session.commit()
        session.refresh(collection)
    return collection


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


_PLACEMENT_ATTEMPTS = 3


def place_collection(
    session: Session, parent: Optional[Collection], name: str
) -> Collection:
    """Give *parent* a child called *name*, the caller having found no live one.

    A trashed child of that name comes back instead of a second one beside it.
    Otherwise a new collection takes a free path, so a trashed collection with
    another name keeps its contents and path for its own restore. Two imports
    can place the same folder at once: the loser's insert meets the unique
    path index, and it adopts the winner's collection when that has the same
    name, or takes the next free path. Flushes and leaves the commit to the
    caller.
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
    for _attempt in range(_PLACEMENT_ATTEMPTS):
        slug = free_collection_slug(session, parent_path, name)
        created = Collection(
            name=collection_name(name),
            slug=slug,
            parent_id=parent_id,
            path=collection_child_path(parent_path, slug),
        )
        try:
            with session.begin_nested():
                session.add(created)
                session.flush()
        except IntegrityError:
            winner = collection_named(session, parent_id, name, in_trash=False)
            if winner is not None:
                return winner
            continue
        content_changed(session, NEW_COLLECTION, (created.id,))
        return created
    raise OperationError("collection_busy", kind=ErrorKind.BUSY)


def move_collection(
    session: Session,
    collection: Collection,
    *,
    parent: Optional[Collection],
    name: str,
) -> None:
    """Rename *collection*, move it under *parent*, or both, with its subtree.

    The caller has checked authority and that *parent* is outside the subtree.
    A live sibling of that name is ``collection_already_exists``. A trashed one
    is ``collection_name_in_trash``: it still owns the name, and restoring it
    must not leave two of one name side by side. The collection keeps its
    slug, and so its URL, when that slug is free at the destination.

    Every rewritten descendant path is checked against the rest of the table,
    trashed rows included, before any row changes. With the new path free,
    only an orphan, whose parent was purged, can hold one; that is
    ``collection_path_conflict``. Checking first keeps the refusal a conflict
    rather than an integrity error, which on PostgreSQL would also abort the
    transaction. Leaves the commit to the caller.
    """
    parent_id = parent.id if parent else None
    if collection_named(
        session, parent_id, name, in_trash=False, exclude_id=collection.id
    ):
        raise OperationError("collection_already_exists", kind=ErrorKind.CONFLICT)
    if collection_named(
        session, parent_id, name, in_trash=True, exclude_id=collection.id
    ):
        raise OperationError("collection_name_in_trash", kind=ErrorKind.CONFLICT)
    parent_path = parent.path if parent else None
    slug = free_collection_slug(
        session,
        parent_path,
        name,
        keep=collection.slug if name == collection.name else None,
        exclude_id=collection.id,
    )
    new_path = collection_child_path(parent_path, slug)
    old_prefix = collection.path
    descendants = session.exec(
        select(Collection).where(
            col(Collection.path).startswith(old_prefix + "/", autoescape=True)
        )
    ).all()
    rewritten = {
        row.id: collection_child_path(new_path, row.path[len(old_prefix) + 1 :])
        for row in descendants
    }
    subtree = {collection.id, *rewritten}
    held = session.exec(
        select(Collection.path).where(
            (col(Collection.path) == new_path)
            | col(Collection.path).startswith(new_path + "/", autoescape=True),
            col(Collection.id).not_in(subtree),
        )
    ).all()
    if set(held) & {new_path, *rewritten.values()}:
        raise OperationError("collection_path_conflict", kind=ErrorKind.CONFLICT)

    for row in descendants:
        row.path = rewritten[row.id]
        session.add(row)
    collection.parent_id = parent_id
    collection.name = collection_name(name)
    collection.slug = slug
    collection.path = new_path
    session.add(collection)
    content_changed(session, "collection", [collection.id])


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


def list_collections(session: Session) -> List[Collection]:
    return list(session.exec(select(Collection).order_by(Collection.path)).all())


def collection_descendant_paths(session: Session, root_path: str) -> List[str]:
    """Return root_path plus all descendant paths (for prefix filtering)."""
    stmt = select(Collection.path).where(
        (col(Collection.path) == root_path)
        | col(Collection.path).startswith(root_path + "/")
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


def _tag_key(name: str) -> str:
    """What two spellings of one tag share: case and separators do not count.

    A comma counts as a separator because form fields join tag names with it.
    """
    folded = unicodedata.normalize("NFC", name).casefold()
    return _TAG_SEPARATORS.sub("-", folded).strip("-")


def find_tag(session: Session, name: str) -> Optional[Tag]:
    """The tag called *name*, trashed ones included, in any spelling of it.

    Names that share a slug are different tags: every CJK or Cyrillic name slugs
    to ``model``, and ``PLA+`` slugs like ``PLA``. The slug only narrows the
    rows whose names are compared.
    """
    exact = session.exec(select(Tag).where(Tag.name == name)).first()
    if exact is not None:
        return exact
    slug, key = tag_slug(name), _tag_key(name)
    sharing_slug = session.exec(
        select(col(Tag.id), col(Tag.name))
        .where(
            (col(Tag.slug) == slug)
            | col(Tag.slug).startswith(f"{slug}-", autoescape=True)
        )
        .order_by(col(Tag.id))
    )
    found = next(
        (tag_id for tag_id, other in sharing_slug if _tag_key(other) == key), None
    )
    return session.get(Tag, found) if found is not None else None


def _free_tag_slug(session: Session, name: str) -> str:
    def taken(slug: str) -> bool:
        return session.exec(select(Tag.id).where(Tag.slug == slug)).first() is not None

    return ensure_unique_slug(tag_slug(name), taken, max_length=column_length(Tag.slug))


def add_tag(session: Session, name: str) -> tuple[Tag, bool]:
    """Insert the tag called *name*, the caller having found none.

    Two imports can add tags at once. The loser of the unique index adopts the
    winner's tag when it is the same one, or takes the next free slug. Returns
    the tag and whether this call created it. Flushes and leaves the commit to
    the caller.
    """
    for _attempt in range(_PLACEMENT_ATTEMPTS):
        created = Tag(name=tag_name(name), slug=_free_tag_slug(session, name))
        try:
            with session.begin_nested():
                session.add(created)
                session.flush()
        except IntegrityError:
            winner = find_tag(session, name)
            if winner is not None:
                return winner, False
            continue
        return created, True
    raise OperationError("tag_busy", kind=ErrorKind.BUSY)


def _resolve_tags(session: Session, names: Iterable[str]) -> tuple[List[Tag], bool]:
    """The live tag of each name, once, and whether any row changed."""
    tags: dict[int, Tag] = {}
    changed = False
    for raw in names:
        name = raw.strip()
        if not name:
            continue
        tag = find_tag(session, name)
        if tag is None:
            tag, created = add_tag(session, name)
            changed = changed or created
        if tag.deleted_at is not None:
            tag.deleted_at = None
            tag.deleted_by = None
            session.add(tag)
            session.flush()
            changed = True
        tags[stored_id(tag)] = tag
    return list(tags.values()), changed


def resolve_or_create_tags(session: Session, names: Iterable[str]) -> List[Tag]:
    """Map tag names to live tags, committing any it creates or revives."""
    tags, changed = _resolve_tags(session, names)
    if changed:
        session.commit()
    return tags


def resolve_or_create_tags_in_transaction(
    session: Session, names: Iterable[str]
) -> List[Tag]:
    """Resolve live tags without committing the caller's transaction."""
    return _resolve_tags(session, names)[0]


def parse_tag_input(value: Optional[str]) -> List[str]:
    if not value:
        return []
    return [t.strip() for t in value.split(",") if t.strip()]


def list_tags(session: Session) -> List[Tag]:
    return list(session.exec(select(Tag).order_by(Tag.name)).all())
