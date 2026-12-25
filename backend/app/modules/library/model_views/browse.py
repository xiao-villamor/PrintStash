"""Authoritative mixed card pages with keyset continuation.

A page is one consistent catalog state. Its cursor is a signed position in the
view's total order, (value nulls last, value, kind, id): a continuation reads
the rows after the last one shown under the current catalog. A library scan
commits dozens of catalog writes per second, so a cursor bound to one revision
expired before anyone could scroll; a position stays valid across inserts and
deletes elsewhere, never repeating or skipping a row that did not move. The
displayed list learns about rows added before the position from the authority
probe. Only search relevance, whose rank depends on the whole corpus, keeps its
cursor bound to the catalog revision. Any cursor is bound to the authorization
revision, so an access change still requires a refresh.

Every query and projection of one page must observe the same authority. A page
or preview is built inside one read snapshot (``read_snapshot``: a WAL snapshot
on SQLite, a repeatable-read transaction on PostgreSQL), so catalog commits
during construction, dozens per second while a library scan runs, cannot mix
states and do not reject the read. An access change committed during the read
still rejects it: the authorization revision is read again after the snapshot
ends, since the snapshot alone would publish rows the reader just lost. When the
caller's transaction has already written, no snapshot is taken and a second full
revision read rejects any race.

Derived mesh measurements advance ``geometry_revision`` instead of the catalog
revision (``library_browse_v5``). Only a view that filters by measured extent
reads them for membership, so only its pages and cursors bind that revision; a
card's displayed extent reaches a loaded page through the arrival read.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import json
import re
from datetime import datetime
from decimal import Decimal
from typing import Literal, NamedTuple

from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import (
    Float,
    Integer,
    String,
    and_,
    case,
    cast,
    func,
    literal,
    null,
    or_,
    select,
    union_all,
)
from sqlalchemy.orm import lazyload
from sqlalchemy.orm.attributes import set_committed_value
from sqlalchemy.sql import Select, Subquery
from sqlmodel import Session, col

from app.core.config import settings
from app.core.errors import ErrorKind, OperationError
from app.db.models import (
    Collection,
    File,
    LibraryRevision,
    Model,
    MultipartModel,
    MultipartModelChoice,
    MultipartModelStar,
    MultipartModelTagLink,
    Tag,
    User,
)
from app.db.scopes import live
from app.db.transactions import read_snapshot
from app.modules.identity import rbac
from app.modules.library import collection_covers, multipart_models
from app.schemas.collection_covers import ImageCover, ModelsCover
from app.schemas.library_browse import (
    BrowseKind,
    BrowseModel,
    BrowseMultipart,
    BrowsePage,
    BrowseQuery,
    BrowseRevisionRead,
    BrowseSelectionCollection,
    BrowseSelectionModel,
    BrowseSelectionMultipart,
    BrowseSelectionPage,
    BrowseSelectionQuery,
    BrowseSelectionTag,
    BrowseThumbnail,
    BrowseThumbnailsRead,
    CollectionPreviewRead,
    LibraryPreviewItem,
    LibraryView,
)
from app.schemas.models import ModelFilters, ModelSort

from .access import accessible_live_model_ids_stmt
from .filters import filtered_with_rank
from .listing import read_items_by_ids
from .pagination import _sort_value_and_statement
from .projections import mesh_facts, model_tags
from .thumbnails import thumb_url


class Position(BaseModel):
    """The last row shown, in the view's order."""

    model_config = ConfigDict(extra="forbid", strict=True)
    value_type: Literal["null", "text", "number", "decimal", "datetime"]
    value: str | float | None
    kind: BrowseKind
    id: int = Field(gt=0, le=2**63 - 1)


class _Continuation(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    version: Literal[2] = 2
    key: str
    authorization: str
    # Set only for a corpus-relative order (search relevance).
    revision: str | None
    total: int = Field(ge=0)
    direct: bool


class Cursor(_Continuation):
    after: Position


class SelectedEntry(BaseModel):
    """The last item a selection read answered, in (kind, id) order."""

    model_config = ConfigDict(extra="forbid", strict=True)
    kind: BrowseKind
    id: int = Field(gt=0, le=2**63 - 1)


class SelectionCursor(_Continuation):
    selected: SelectedEntry


_LEGACY_OFFSET_CURSOR = re.compile(rb'^\{"version":1,')


def _position(row) -> Position:
    value = row.value
    kind = BrowseKind(row.kind)
    if value is None:
        return Position(value_type="null", value=None, kind=kind, id=row.id)
    if isinstance(value, datetime):
        return Position(
            value_type="datetime", value=value.isoformat(), kind=kind, id=row.id
        )
    if isinstance(value, str):
        return Position(value_type="text", value=value, kind=kind, id=row.id)
    if isinstance(value, Decimal):
        # An exact aggregate (PostgreSQL avg) keeps its digits: a float would
        # compare unequal to the stored value and repeat or skip the row.
        return Position(value_type="decimal", value=str(value), kind=kind, id=row.id)
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return Position(value_type="number", value=float(value), kind=kind, id=row.id)
    raise TypeError(f"browse_sort_value_unsupported:{type(value).__name__}")


def _after(session: Session, source, position: Position, *, descending: bool):
    """Rows strictly after ``position`` in ``_page_items``' order."""
    column = source.c.value
    tie = or_(
        source.c.kind > position.kind.value,
        and_(source.c.kind == position.kind.value, source.c.id > position.id),
    )
    if position.value_type == "null":
        return and_(column.is_(None), tie)
    value: object = position.value
    if position.value_type == "datetime":
        value = datetime.fromisoformat(str(position.value))
    elif position.value_type == "decimal":
        value = Decimal(str(position.value))
    elif position.value_type == "text":
        # The order compares folded names under an explicit collation; the
        # comparison must use the same one.
        column = column.collate(
            "C" if session.get_bind().dialect.name == "postgresql" else "BINARY"
        )
    beyond = column < value if descending else column > value
    return or_(source.c.value.is_(None), beyond, and_(column == value, tie))


def revision(session: Session) -> BrowseRevisionRead:
    """Cheap catalog/access discriminator; this never grants resource access."""
    row = session.execute(
        select(
            col(LibraryRevision.epoch),
            col(LibraryRevision.revision),
            col(LibraryRevision.authorization_revision),
            col(LibraryRevision.geometry_revision),
        ).where(col(LibraryRevision.id) == 1)
    ).one_or_none()
    if row is None:
        raise OperationError("browse_revision_unavailable", kind=ErrorKind.UNAVAILABLE)
    return BrowseRevisionRead(
        browse_revision=f"{row.epoch}:{row.revision}",
        authorization_revision=f"{row.epoch}:{row.authorization_revision}",
        geometry_revision=f"{row.epoch}:{row.geometry_revision}",
    )


def _reads_geometry(filters: ModelFilters) -> bool:
    """Whether membership depends on derived mesh measurements."""
    return any(
        extent is not None
        for extent in (filters.extent_x, filters.extent_y, filters.extent_z)
    )


def _bound(
    authority: BrowseRevisionRead, *, geometry: bool
) -> tuple[str, str, str | None]:
    """The revisions a read depends on; geometry only for an extent filter."""
    return (
        authority.browse_revision,
        authority.authorization_revision,
        authority.geometry_revision if geometry else None,
    )


def _revision(session: Session) -> str:
    return revision(session).browse_revision


def _key(user: User, query: BrowseQuery) -> str:
    inputs = query.model_dump(mode="json", exclude={"cursor"})
    if not query.auto_scope:
        inputs.pop("auto_scope")
    for field, value in inputs.items():
        if isinstance(value, list):
            inputs[field] = sorted(set(value))
    inputs["collection"] = (
        inputs["collection"].strip().strip("/").lower()
        if inputs["collection"] is not None
        else None
    )
    inputs["q"] = inputs["q"].strip() if inputs["q"] is not None else None
    raw = json.dumps(
        [user.id, user.auth_version, user.is_active, user.is_superuser, inputs],
        sort_keys=True,
        separators=(",", ":"),
    ).encode()
    return hashlib.sha256(raw).hexdigest()


def _encode(cursor: _Continuation) -> str:
    data = (
        base64.urlsafe_b64encode(cursor.model_dump_json().encode()).decode().rstrip("=")
    )
    signature = hmac.new(
        settings.jwt_secret.encode(), data.encode(), hashlib.sha256
    ).hexdigest()
    return f"{data}.{signature}"


def _decode[C: _Continuation](token: str, key: str, contract: type[C]) -> C:
    try:
        data, signature = token.split(".")
        expected = hmac.new(
            settings.jwt_secret.encode(), data.encode(), hashlib.sha256
        ).hexdigest()
        if not hmac.compare_digest(signature, expected):
            raise ValueError("signature")
        payload = base64.b64decode(
            data + "=" * (-len(data) % 4), altchars=b"-_", validate=True
        )
        if _LEGACY_OFFSET_CURSOR.match(payload):
            legacy = True
        else:
            legacy = False
            parsed = contract.model_validate_json(payload)
            if parsed.key != key:
                raise ValueError("binding")
    except (ValueError, binascii.Error, ValidationError) as exc:
        raise OperationError("browse_cursor_invalid") from exc
    if legacy:
        # An offset cursor this server signed before keyset continuation: its
        # list is still displayed, so the client reloads it instead of failing.
        raise OperationError("browse_refresh_required", kind=ErrorKind.CONFLICT)
    return parsed


def _fold(session: Session, expression):
    # SQLite lower is ASCII-only. PostgreSQL lower follows database locale, so
    # translate explicitly gives both engines the same Unicode-preserving rule.
    if session.get_bind().dialect.name == "postgresql":
        return func.translate(
            expression, "ABCDEFGHIJKLMNOPQRSTUVWXYZ", "abcdefghijklmnopqrstuvwxyz"
        ).collate("C")
    return func.lower(expression).collate("BINARY")


def _visible_collections(session: Session, user: User):
    return rbac.accessible_collection_ids_stmt(session, user)


def _live_folder_scope(entity, visible, user):
    return or_(
        col(entity.collection_id).in_(visible),
        col(entity.collection_id).is_(None) if user.is_superuser else literal(False),
    )


def _multipart_statement(session: Session, user: User, filters: ModelFilters, visible):
    stmt = select(MultipartModel).where(
        live(MultipartModel), _live_folder_scope(MultipartModel, visible, user)
    )
    if filters.collection:
        path = filters.collection.strip().strip("/").lower()
        folders = select(col(Collection.id)).where(
            live(Collection),
            col(Collection.path) == path
            if filters.direct
            else or_(
                col(Collection.path) == path,
                col(Collection.path).startswith(path + "/"),
            ),
        )
        stmt = stmt.where(col(MultipartModel.collection_id).in_(folders))
    elif filters.direct:
        stmt = stmt.where(col(MultipartModel.collection_id).is_(None))
    for tag in dict.fromkeys(
        value.strip().lower() for value in filters.tag if value.strip()
    ):
        stmt = stmt.where(
            col(MultipartModel.id).in_(
                select(col(MultipartModelTagLink.multipart_model_id))
                .join(Tag, col(Tag.id) == col(MultipartModelTagLink.tag_id))
                .where(col(Tag.slug) == tag, live(Tag))
            )
        )
    if filters.favorites:
        stmt = stmt.where(
            col(MultipartModel.id).in_(
                select(col(MultipartModelStar.multipart_model_id)).where(
                    col(MultipartModelStar.user_id) == user.id
                )
            )
        )
    if filters.q and filters.q.strip():
        # LIKE wildcards are literal input, not a secondary query language.
        needle = filters.q.strip().translate(
            str.maketrans("ABCDEFGHIJKLMNOPQRSTUVWXYZ", "abcdefghijklmnopqrstuvwxyz")
        )
        pattern = (
            "%"
            + needle.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
            + "%"
        )
        stmt = stmt.where(
            or_(
                _fold(session, col(MultipartModel.name)).like(pattern, escape="\\"),
                _fold(session, col(MultipartModel.description)).like(
                    pattern, escape="\\"
                ),
                col(MultipartModel.id).in_(
                    select(col(MultipartModelTagLink.multipart_model_id))
                    .join(Tag, col(Tag.id) == col(MultipartModelTagLink.tag_id))
                    .where(
                        live(Tag),
                        or_(
                            _fold(session, col(Tag.name)).like(pattern, escape="\\"),
                            _fold(session, col(Tag.slug)).like(pattern, escape="\\"),
                        ),
                    )
                ),
            )
        )
    member_filters = filters.model_copy(
        update={
            "collection": None,
            "direct": False,
            "q": None,
            "tag": [],
            "favorites": False,
        }
    )
    if member_filters != ModelFilters():
        members, _rank = filtered_with_rank(
            session, user, member_filters, visible=visible
        )
        members = members.where(_live_folder_scope(Model, visible, user))
        stmt = stmt.where(
            col(MultipartModel.id).in_(
                select(col(MultipartModelChoice.multipart_model_id)).where(
                    or_(
                        col(MultipartModelChoice.source_file_id).is_(None),
                        col(MultipartModelChoice.source_file_id).in_(
                            select(col(File.id)).where(live(File))
                        ),
                    ),
                    col(MultipartModelChoice.model_id).in_(
                        members.with_only_columns(col(Model.id))
                    ),
                )
            )
        )
    return stmt


class _Source(NamedTuple):
    models: Select
    groups: Select
    # Ordered by search rank, which depends on the whole corpus.
    ranked: bool

    @property
    def entries(self) -> Subquery:
        return union_all(self.models, self.groups).subquery("browse_entries")

    def by_identity(self, selected: SelectedEntry | None, limit: int):
        """The next ``limit`` items in (kind, id) order, each kind stopping early."""
        models = (
            self.models.outerjoin(
                Collection, col(Collection.id) == col(Model.collection_id)
            )
            .with_only_columns(
                literal(BrowseKind.MODEL.value).label("kind"),
                col(Model.id).label("id"),
                col(Model.name).label("name"),
                col(Model.edit_version).label("edit_version"),
                col(Model.collection_id).label("collection_id"),
                col(Collection.path).label("path"),
            )
            .order_by(col(Model.id))
        )
        groups = self.groups.with_only_columns(
            literal(BrowseKind.MULTIPART.value).label("kind"),
            col(MultipartModel.id).label("id"),
            col(MultipartModel.name).label("name"),
            cast(null(), Integer).label("edit_version"),
            cast(null(), Integer).label("collection_id"),
            cast(null(), String).label("path"),
        ).order_by(col(MultipartModel.id))
        if selected is None:
            parts = [models, groups]
        elif selected.kind is BrowseKind.MODEL:
            parts = [models.where(col(Model.id) > selected.id), groups]
        else:
            parts = [groups.where(col(MultipartModel.id) > selected.id)]
        page = union_all(
            *(select(part.limit(limit).subquery()) for part in parts)
        ).subquery("selected_entries")
        return select(page).order_by(page.c.kind, page.c.id).limit(limit)


def _source(session: Session, user: User, query: BrowseQuery) -> _Source:
    filters = query.filters()
    visible = _visible_collections(session, user)
    models, rank = filtered_with_rank(session, user, filters, visible=visible)
    models = models.where(_live_folder_scope(Model, visible, user))
    if query.view is LibraryView.MULTIPART:
        models = models.where(literal(False))
    models, value = _sort_value_and_statement(models, query.sort, rank)
    if query.sort in (ModelSort.NAME_ASC, ModelSort.NAME_DESC):
        value = _fold(session, col(Model.name))
        group_value = _fold(session, col(MultipartModel.name))
    elif query.sort in (ModelSort.DATE_ASC, ModelSort.DATE_DESC) or (
        query.sort is ModelSort.RELEVANCE and rank is None
    ):
        group_value = col(MultipartModel.updated_at)
    else:
        group_value = cast(
            literal(None), value.type if value.type is not None else Float
        )
    model_rows = models.with_only_columns(
        col(Model.id).label("id"),
        literal(BrowseKind.MODEL.value).label("kind"),
        value.label("value"),
    )
    groups = _multipart_statement(session, user, filters, visible).with_only_columns(
        col(MultipartModel.id).label("id"),
        literal(BrowseKind.MULTIPART.value).label("kind"),
        group_value.label("value"),
    )
    return _Source(
        models=model_rows,
        groups=groups,
        ranked=query.sort is ModelSort.RELEVANCE and rank is not None,
    )


def _confirm_access(session: Session, authorization_revision: str) -> None:
    """Reject a snapshot read whose access changed before it was published."""
    if revision(session).authorization_revision != authorization_revision:
        raise OperationError("browse_refresh_required", kind=ErrorKind.CONFLICT)


def page_items(session: Session, user: User, query: BrowseQuery) -> BrowsePage:
    with read_snapshot(session) as snapshot:
        page = _page_items(session, user, query, snapshot=snapshot)
    if snapshot:
        _confirm_access(session, page.authorization_revision)
    return page


class _Listing[C: _Continuation](NamedTuple):
    """One authorized view of the library, at its start or a continuation."""

    authority: BrowseRevisionRead
    geometry: bool
    key: str
    cursor: C | None
    source: _Source
    pinned_revision: str | None
    total: int
    direct: bool

    def continuation(self) -> dict[str, str | int | bool | None]:
        return {
            "key": self.key,
            "authorization": self.authority.authorization_revision,
            "revision": self.pinned_revision,
            "total": self.total,
            "direct": self.direct,
        }

    def require_unchanged(self, session: Session) -> None:
        if _bound(revision(session), geometry=self.geometry) != _bound(
            self.authority, geometry=self.geometry
        ):
            raise OperationError("browse_refresh_required", kind=ErrorKind.CONFLICT)


def _open_listing[C: _Continuation](
    session: Session, user: User, query: BrowseQuery, contract: type[C]
) -> _Listing[C]:
    """Resolve who reads, which view, and from where, for every read of its items."""
    authenticated_version = user.auth_version
    authority = revision(session)
    browse_revision = authority.browse_revision
    # Refresh authorization inside the authority window instead of relying on
    # the identity map populated by the earlier authentication dependency.
    session.refresh(user)
    if not user.is_active or user.auth_version != authenticated_version:
        raise OperationError("collection_permission_denied", kind=ErrorKind.FORBIDDEN)
    if (
        query.printer_id is not None or query.printer_presence is not None
    ) and not user.is_superuser:
        raise OperationError("admin_required", kind=ErrorKind.FORBIDDEN)
    key = _key(user, query)
    cursor = _decode(query.cursor, key, contract) if query.cursor is not None else None
    if cursor is not None and cursor.authorization != authority.authorization_revision:
        raise OperationError("browse_refresh_required", kind=ErrorKind.CONFLICT)
    effective_direct = cursor.direct if cursor is not None else query.direct
    source = _source(
        session, user, query.model_copy(update={"direct": effective_direct})
    )
    pinned_revision = browse_revision if source.ranked else None
    if cursor is not None and cursor.revision != pinned_revision:
        raise OperationError("browse_refresh_required", kind=ErrorKind.CONFLICT)
    total = (
        cursor.total
        if cursor is not None
        else session.execute(
            select(func.count()).select_from(source.entries)
        ).scalar_one()
    )
    if cursor is None and query.auto_scope and effective_direct and total == 0:
        effective_direct = False
        source = _source(session, user, query.model_copy(update={"direct": False}))
        total = session.execute(
            select(func.count()).select_from(source.entries)
        ).scalar_one()
    return _Listing(
        authority=authority,
        geometry=_reads_geometry(query),
        key=key,
        cursor=cursor,
        source=source,
        pinned_revision=pinned_revision,
        total=total,
        direct=effective_direct,
    )


def _page_items(
    session: Session, user: User, query: BrowseQuery, *, snapshot: bool
) -> BrowsePage:
    listing = _open_listing(session, user, query, Cursor)
    entries, cursor = listing.source.entries, listing.cursor
    authority = listing.authority
    descending = query.sort in {
        ModelSort.DATE_DESC,
        ModelSort.NAME_DESC,
        ModelSort.SUCCESS_DESC,
        ModelSort.PRINTED_DESC,
        ModelSort.RELEVANCE,
    }
    order = entries.c.value.desc() if descending else entries.c.value.asc()
    statement = select(entries).order_by(
        case((entries.c.value.is_(None), 1), else_=0),
        order,
        entries.c.kind.asc(),
        entries.c.id.asc(),
    )
    if cursor is not None:
        statement = statement.where(
            _after(session, entries, cursor.after, descending=descending)
        )
    rows = list(session.execute(statement.limit(query.limit + 1)))
    has_more = len(rows) > query.limit
    rows = rows[: query.limit]
    model_ids = [row.id for row in rows if row.kind == BrowseKind.MODEL.value]
    group_ids = [row.id for row in rows if row.kind == BrowseKind.MULTIPART.value]
    models = {item.id: item for item in read_items_by_ids(session, user, model_ids)}
    groups = {
        item.id: item
        for item in multipart_models.read_items_by_ids(session, user, group_ids)
    }
    if not snapshot:
        listing.require_unchanged(session)
    items = [
        BrowseModel(model=models[row.id])
        if row.kind == BrowseKind.MODEL.value
        else BrowseMultipart(multipart=groups[row.id])
        for row in rows
    ]
    next_cursor = (
        _encode(
            Cursor.model_validate(
                listing.continuation() | {"after": _position(rows[-1])}
            )
        )
        if has_more
        else None
    )
    return BrowsePage(
        items=items,
        next_cursor=next_cursor,
        total=listing.total,
        browse_revision=authority.browse_revision,
        authorization_revision=authority.authorization_revision,
        geometry_revision=authority.geometry_revision if listing.geometry else None,
        effective_direct=listing.direct,
    )


def selection_items(
    session: Session, user: User, query: BrowseSelectionQuery
) -> BrowseSelectionPage:
    """What a batch action needs of every item ``page_items`` lists for a view.

    Items come in (kind, id) order: a selection has no visible order, and this
    one spares each continuation from sorting the whole view again.
    """
    with read_snapshot(session) as snapshot:
        page = _selection_items(session, user, query, snapshot=snapshot)
    if snapshot:
        _confirm_access(session, page.authorization_revision)
    return page


def _selection_items(
    session: Session, user: User, query: BrowseSelectionQuery, *, snapshot: bool
) -> BrowseSelectionPage:
    listing = _open_listing(session, user, query, SelectionCursor)
    selected = listing.cursor.selected if listing.cursor is not None else None
    rows = list(session.execute(listing.source.by_identity(selected, query.limit + 1)))
    has_more = len(rows) > query.limit
    rows = rows[: query.limit]
    models = [row for row in rows if row.kind == BrowseKind.MODEL.value]
    paths = {
        row.collection_id: row.path for row in models if row.collection_id is not None
    }
    tags = model_tags(session, [row.id for row in models])
    edit_epoch = session.execute(
        select(col(LibraryRevision.epoch)).where(col(LibraryRevision.id) == 1)
    ).scalar_one()
    if not snapshot:
        listing.require_unchanged(session)
    return BrowseSelectionPage(
        edit_epoch=edit_epoch,
        models=[
            BrowseSelectionModel(
                id=row.id,
                name=row.name,
                edit_version=row.edit_version,
                collection_id=row.collection_id,
                tag_ids=sorted(
                    tags.by_model.get(row.id, []), key=tags.names.__getitem__
                ),
            )
            for row in models
        ],
        multipart=[
            BrowseSelectionMultipart(id=row.id, name=row.name)
            for row in rows
            if row.kind == BrowseKind.MULTIPART.value
        ],
        collections=[
            BrowseSelectionCollection(id=collection_id, path=path)
            for collection_id, path in paths.items()
        ],
        tags=[
            BrowseSelectionTag(id=tag_id, name=name)
            for tag_id, name in tags.names.items()
        ],
        next_cursor=_encode(
            SelectionCursor.model_validate(
                listing.continuation()
                | {
                    "selected": SelectedEntry(
                        kind=BrowseKind(rows[-1].kind), id=rows[-1].id
                    )
                }
            )
        )
        if has_more
        else None,
        total=listing.total,
        authorization_revision=listing.authority.authorization_revision,
    )


def thumbnail_items(
    session: Session, user: User, model_ids: list[int]
) -> BrowseThumbnailsRead:
    """Bounded image and measurement arrivals without recomputing card membership.

    Ordinary catalog writes may happen during this read. Access changes require
    retiring the response, and clients must also compare this authorization
    revision with the revision of their displayed page before patching URLs.
    """
    if (
        not model_ids
        or len(model_ids) > 24
        or any(model_id <= 0 for model_id in model_ids)
    ):
        raise OperationError("browse_thumbnail_ids_invalid")
    authenticated_version = user.auth_version
    authority = revision(session)
    actor = session.execute(
        select(
            col(User.auth_version), col(User.is_active), col(User.is_superuser)
        ).where(col(User.id) == user.id)
    ).one_or_none()
    if (
        actor is None
        or not actor.is_active
        or actor.auth_version != authenticated_version
    ):
        raise OperationError("collection_permission_denied", kind=ErrorKind.FORBIDDEN)
    set_committed_value(user, "is_superuser", actor.is_superuser)
    ids = list(dict.fromkeys(model_ids))
    requested = col(Model.id).in_(ids)
    # Only the columns the cover references read, straight from this
    # transaction; an identity-map Model could carry stale cover columns.
    rows = session.execute(
        select(
            col(Model.id),
            Model.cover_filename,
            col(Model.thumbnail_file_id),
            col(Model.thumbnail_path),
        ).where(
            requested,
            # Bounding the access scope to the requested Models keeps SQLite
            # from evaluating it across the whole catalog first.
            col(Model.id).in_(
                accessible_live_model_ids_stmt(session, user).where(requested)
            ),
            _live_folder_scope(Model, _visible_collections(session, user), user),
        )
    ).all()
    models = {model.id: model for model in rows}
    from .previews import summaries as preview_summaries

    previews = preview_summaries(session, rows)
    _, bounding_boxes = mesh_facts(session, list(models))
    items = [
        BrowseThumbnail(
            model_id=model_id,
            thumbnail_url=thumb_url(models[model_id]),
            previews=previews[model_id],
            bounding_box=bounding_boxes.get(model_id),
        )
        for model_id in ids
        if model_id in models
    ]
    if revision(session).authorization_revision != authority.authorization_revision:
        raise OperationError("browse_refresh_required", kind=ErrorKind.CONFLICT)
    return BrowseThumbnailsRead(
        items=items, authorization_revision=authority.authorization_revision
    )


def collection_preview(
    session: Session, user: User, collection: str
) -> CollectionPreviewRead:
    """Four cover references in browse order, without full card hydration/counts."""
    with read_snapshot(session) as snapshot:
        preview = _collection_preview(session, user, collection, snapshot=snapshot)
    if snapshot:
        _confirm_access(session, preview.authorization_revision)
    return preview


def _collection_preview(
    session: Session, user: User, collection: str, *, snapshot: bool
) -> CollectionPreviewRead:
    authenticated_version = user.auth_version
    authority = revision(session)
    session.refresh(user)
    if not user.is_active or user.auth_version != authenticated_version:
        raise OperationError("collection_permission_denied", kind=ErrorKind.FORBIDDEN)
    custom_collection = session.execute(
        select(
            col(Collection.id),
            col(Collection.path),
            col(Collection.cover_selection),
        ).where(
            col(Collection.path) == collection.strip().strip("/").lower(),
            col(Collection.cover_selection).is_not(None),
            live(Collection),
            col(Collection.id).in_(rbac.accessible_collection_ids_stmt(session, user)),
        )
    ).one_or_none()
    selection = (
        collection_covers.read_cover(
            session, user, custom_collection.path, custom_collection.cover_selection
        )
        if custom_collection is not None
        else None
    )
    if isinstance(selection, ImageCover):
        assert custom_collection is not None and custom_collection.id is not None
        if not snapshot and _bound(revision(session), geometry=False) != _bound(
            authority, geometry=False
        ):
            raise OperationError("browse_refresh_required", kind=ErrorKind.CONFLICT)
        return CollectionPreviewRead(
            items=[],
            authorization_revision=authority.authorization_revision,
            image_url=collection_covers.image_url(
                custom_collection.id, selection.filename
            ),
        )

    if isinstance(selection, ModelsCover):
        rows = [(BrowseKind.MODEL.value, model_id) for model_id in selection.model_ids]
    else:
        source = _source(session, user, BrowseQuery(collection=collection)).entries
        rows = list(
            session.execute(
                select(source.c.kind, source.c.id)
                .order_by(source.c.value.desc(), source.c.kind.asc(), source.c.id.asc())
                .limit(4)
            ).tuples()
        )
    model_ids = [item_id for kind, item_id in rows if kind == BrowseKind.MODEL.value]
    group_ids = [
        item_id for kind, item_id in rows if kind == BrowseKind.MULTIPART.value
    ]
    models = (
        {
            model.id: thumb_url(model)
            for model in session.scalars(
                select(Model)
                .options(lazyload(Model.tags), lazyload(Model.collection_rel))
                .where(col(Model.id).in_(model_ids))
            )
        }
        if model_ids
        else {}
    )
    groups = {
        item.id: item.cover_thumbnail_url
        for item in multipart_models.read_items_by_ids(session, user, group_ids)
    }
    if not snapshot and _bound(revision(session), geometry=False) != _bound(
        authority, geometry=False
    ):
        raise OperationError("browse_refresh_required", kind=ErrorKind.CONFLICT)
    return CollectionPreviewRead(
        items=[
            LibraryPreviewItem(
                kind=BrowseKind(kind),
                id=item_id,
                thumbnail_url=(
                    models if kind == BrowseKind.MODEL.value else groups
                ).get(item_id),
            )
            for kind, item_id in rows
        ],
        authorization_revision=authority.authorization_revision,
    )
