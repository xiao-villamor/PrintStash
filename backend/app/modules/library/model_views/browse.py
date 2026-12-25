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
from typing import Literal, NamedTuple

from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import Float, cast, func, literal, or_, select
from sqlalchemy.orm import lazyload
from sqlalchemy.orm.attributes import set_committed_value
from sqlmodel import Session, col
from sqlmodel import select as select_rows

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
from app.modules.media.thumbnail_urls import thumb_url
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
from .browse_entries import BrowseEntries, CardOrder, Cards, Position, SelectedEntry
from .filters import filtered_with_rank, names_its_models, revision_status_match
from .listing import read_items_by_ids
from .pagination import _sort_value_and_statement
from .projections import mesh_facts, model_tags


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


class SelectionCursor(_Continuation):
    selected: SelectedEntry


_LEGACY_OFFSET_CURSOR = re.compile(rb'^\{"version":1,')


def revision(session: Session) -> BrowseRevisionRead:
    """Cheap catalog/access discriminator; this never grants resource access."""
    row = session.exec(
        select_rows(
            col(LibraryRevision.epoch),
            col(LibraryRevision.revision),
            col(LibraryRevision.authorization_revision),
            col(LibraryRevision.geometry_revision),
        ).where(col(LibraryRevision.id) == 1)
    ).one_or_none()
    if row is None:
        raise OperationError("browse_revision_unavailable", kind=ErrorKind.UNAVAILABLE)
    epoch, catalog, authorization, geometry = row
    return BrowseRevisionRead(
        browse_revision=f"{epoch}:{catalog}",
        authorization_revision=f"{epoch}:{authorization}",
        geometry_revision=f"{epoch}:{geometry}",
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


def _revision_scan(session: Session, user: User, filters: ModelFilters, visible):
    candidates = filters.model_copy(update={"revision_status": []})
    models, _ = filtered_with_rank(session, user, candidates, visible=visible)
    return models.where(revision_status_match(filters, by_model=True)), candidates


def _multipart_statement(
    session: Session,
    user: User,
    filters: ModelFilters,
    visible,
    *,
    date_scan: bool = False,
):
    """Matching sets. ``BrowseEntries`` checks an administrator's folders."""
    folder = col(MultipartModel.collection_id)
    stmt = select(MultipartModel).where(live(MultipartModel))
    if not user.is_superuser:
        stmt = stmt.where(folder.in_(visible))
    if filters.collection:
        path = filters.collection.strip().strip("/").lower()
        folders = select(col(Collection.id)).where(live(Collection))
        stmt = stmt.where(
            folder == folders.where(col(Collection.path) == path).scalar_subquery()
            if filters.direct
            else folder.in_(
                folders.where(
                    or_(
                        col(Collection.path) == path,
                        col(Collection.path).startswith(path + "/"),
                    )
                )
            )
        )
    elif filters.direct:
        stmt = stmt.where(folder.is_(None))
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
        if date_scan:
            members, member_filters = _revision_scan(
                session, user, member_filters, visible
            )
        else:
            members, _rank = filtered_with_rank(
                session, user, member_filters, visible=visible
            )
        if user.is_superuser:
            members = members.where(rbac.in_live_folder(col(Model.collection_id)))
        chosen = select(col(MultipartModelChoice.multipart_model_id)).where(
            or_(
                col(MultipartModelChoice.source_file_id).is_(None),
                select(col(File.id))
                .where(
                    col(File.id) == col(MultipartModelChoice.source_file_id),
                    live(File),
                )
                .correlate(MultipartModelChoice)
                .exists(),
            )
        )
        member = col(MultipartModelChoice.model_id)
        members = members.with_only_columns(col(Model.id))
        if names_its_models(member_filters):
            stmt = stmt.where(
                col(MultipartModel.id).in_(chosen.where(member.in_(members)))
            )
        else:
            of_set = chosen.where(
                col(MultipartModelChoice.multipart_model_id) == col(MultipartModel.id),
                members.where(col(Model.id) == member)
                .correlate(MultipartModelChoice)
                .exists(),
            )
            stmt = stmt.where(of_set.correlate(MultipartModel).exists())
    return stmt


def _entries(session: Session, user: User, query: BrowseQuery) -> BrowseEntries:
    filters = query.filters()
    visible = _visible_collections(session, user)
    models, rank = filtered_with_rank(session, user, filters, visible=visible)
    ordered, value = _sort_value_and_statement(models, query.sort, rank)
    if query.sort in (ModelSort.NAME_ASC, ModelSort.NAME_DESC):
        order = CardOrder.NAME
        value = _fold(session, col(Model.name))
        group_value = _fold(session, col(MultipartModel.name))
    elif query.sort in (ModelSort.DATE_ASC, ModelSort.DATE_DESC) or (
        query.sort is ModelSort.RELEVANCE and rank is None
    ):
        order = CardOrder.DATE
        group_value = col(MultipartModel.updated_at).label("value")
    else:
        order = (
            CardOrder.RANK if query.sort is ModelSort.RELEVANCE else CardOrder.METRIC
        )
        group_value = cast(
            literal(None), value.type if value.type is not None else Float
        )
    groups = _multipart_statement(session, user, filters, visible)
    model_scan = group_scan = None
    if order is CardOrder.DATE and filters.revision_status:
        model_scan, _ = _revision_scan(session, user, filters, visible)
        group_scan = _multipart_statement(
            session, user, filters, visible, date_scan=True
        )
    group_cards = Cards(
        BrowseKind.MULTIPART,
        MultipartModel,
        matching=groups,
        ordered=groups,
        value=group_value,
        date_scan=group_scan,
    )
    model_cards = Cards(
        BrowseKind.MODEL,
        Model,
        matching=models,
        ordered=ordered,
        value=value,
        date_scan=model_scan,
    )
    one_folder = ModelFilters(
        collection=filters.collection if filters.direct else None,
        direct=filters.direct,
    )
    return BrowseEntries(
        (group_cards,)
        if query.view is LibraryView.MULTIPART
        else (model_cards, group_cards),
        order=order,
        descending=query.sort
        in {
            ModelSort.DATE_DESC,
            ModelSort.NAME_DESC,
            ModelSort.SUCCESS_DESC,
            ModelSort.PRINTED_DESC,
            ModelSort.RELEVANCE,
        },
        superuser=user.is_superuser,
        narrowed=not user.is_superuser or filters != one_folder,
        named=names_its_models(filters),
    )


def confirm_access(session: Session, authorization_revision: str) -> None:
    """Reject a snapshot read whose access changed before it was published."""
    if revision(session).authorization_revision != authorization_revision:
        raise OperationError("browse_refresh_required", kind=ErrorKind.CONFLICT)


def page_items(session: Session, user: User, query: BrowseQuery) -> BrowsePage:
    with read_snapshot(session) as snapshot:
        page = _page_items(session, user, query, snapshot=snapshot)
    if snapshot:
        confirm_access(session, page.authorization_revision)
    return page


class _Listing[C: _Continuation](NamedTuple):
    """One authorized view of the library, at its start or a continuation."""

    authority: BrowseRevisionRead
    geometry: bool
    key: str
    cursor: C | None
    entries: BrowseEntries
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
    entries = _entries(
        session, user, query.model_copy(update={"direct": effective_direct})
    )
    ranked = entries.order is CardOrder.RANK
    pinned_revision = browse_revision if ranked else None
    if cursor is not None and cursor.revision != pinned_revision:
        raise OperationError("browse_refresh_required", kind=ErrorKind.CONFLICT)
    total = cursor.total if cursor is not None else entries.total(session)
    if cursor is None and query.auto_scope and effective_direct and total == 0:
        effective_direct = False
        entries = _entries(session, user, query.model_copy(update={"direct": False}))
        total = entries.total(session)
    return _Listing(
        authority=authority,
        geometry=_reads_geometry(query),
        key=key,
        cursor=cursor,
        entries=entries,
        pinned_revision=pinned_revision,
        total=total,
        direct=effective_direct,
    )


def _page_items(
    session: Session, user: User, query: BrowseQuery, *, snapshot: bool
) -> BrowsePage:
    listing = _open_listing(session, user, query, Cursor)
    authority = listing.authority
    rows = listing.entries.rows(
        session,
        after=listing.cursor.after if listing.cursor is not None else None,
        limit=query.limit + 1,
        total=listing.total,
    )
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
                listing.continuation() | {"after": Position.of(rows[-1])}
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
        confirm_access(session, page.authorization_revision)
    return page


def _selection_items(
    session: Session, user: User, query: BrowseSelectionQuery, *, snapshot: bool
) -> BrowseSelectionPage:
    listing = _open_listing(session, user, query, SelectionCursor)
    selected = listing.cursor.selected if listing.cursor is not None else None
    rows = listing.entries.by_identity(session, after=selected, limit=query.limit + 1)
    has_more = len(rows) > query.limit
    rows = rows[: query.limit]
    models = [row for row in rows if row.kind == BrowseKind.MODEL.value]
    paths = {
        row.collection_id: row.path for row in models if row.collection_id is not None
    }
    tags = model_tags(session, [row.id for row in models])
    edit_epoch = session.exec(
        select_rows(col(LibraryRevision.epoch)).where(col(LibraryRevision.id) == 1)
    ).one()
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


class _CoverRow(NamedTuple):
    id: int
    cover_filename: str | None
    thumbnail_file_id: int | None
    thumbnail_path: str | None
    active_design_version_id: int | None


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
    actor = session.exec(
        select_rows(
            col(User.auth_version), col(User.is_active), col(User.is_superuser)
        ).where(col(User.id) == user.id)
    ).one_or_none()
    if actor is None:
        raise OperationError("collection_permission_denied", kind=ErrorKind.FORBIDDEN)
    version, active, is_superuser = actor
    if not active or version != authenticated_version:
        raise OperationError("collection_permission_denied", kind=ErrorKind.FORBIDDEN)
    set_committed_value(user, "is_superuser", is_superuser)
    ids = list(dict.fromkeys(model_ids))
    requested = col(Model.id).in_(ids)
    # Only the columns the cover references read, straight from this
    # transaction; an identity-map Model could carry stale cover columns.
    rows = session.execute(
        select(
            col(Model.id),
            col(Model.cover_filename),
            col(Model.thumbnail_file_id),
            col(Model.thumbnail_path),
            col(Model.active_design_version_id),
        ).where(
            requested,
            # Bounding the access scope to the requested Models keeps SQLite
            # from evaluating it across the whole catalog first.
            col(Model.id).in_(
                accessible_live_model_ids_stmt(session, user).where(requested)
            ),
            rbac.live_folder_scope(
                col(Model.collection_id), user, _visible_collections(session, user)
            ),
        )
    ).all()
    models = {}
    for model_id, filename, file_id, path, active_version_id in rows:
        if model_id is None:
            raise RuntimeError("Stored thumbnail has no Model ID")
        models[model_id] = _CoverRow(
            model_id, filename, file_id, path, active_version_id
        )
    from .previews import summaries as preview_summaries

    previews = preview_summaries(session, list(models.values()))
    _, bounding_boxes = mesh_facts(
        session,
        {
            model_id: model.active_design_version_id
            for model_id, model in models.items()
        },
    )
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
        confirm_access(session, preview.authorization_revision)
    return preview


def _collection_preview(
    session: Session, user: User, collection: str, *, snapshot: bool
) -> CollectionPreviewRead:
    authenticated_version = user.auth_version
    authority = revision(session)
    session.refresh(user)
    if not user.is_active or user.auth_version != authenticated_version:
        raise OperationError("collection_permission_denied", kind=ErrorKind.FORBIDDEN)
    custom_collection = session.exec(
        select_rows(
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
    selection = None
    if custom_collection is not None:
        collection_id, path, cover_selection = custom_collection
        selection = collection_covers.read_cover(session, user, path, cover_selection)
    if isinstance(selection, ImageCover):
        assert custom_collection is not None and collection_id is not None
        if not snapshot and _bound(revision(session), geometry=False) != _bound(
            authority, geometry=False
        ):
            raise OperationError("browse_refresh_required", kind=ErrorKind.CONFLICT)
        return CollectionPreviewRead(
            items=[],
            authorization_revision=authority.authorization_revision,
            image_url=collection_covers.image_url(collection_id, selection.filename),
        )

    if isinstance(selection, ModelsCover):
        rows = [(BrowseKind.MODEL.value, model_id) for model_id in selection.model_ids]
    else:
        entries = _entries(session, user, BrowseQuery(collection=collection))
        rows = [
            (row.kind, row.id)
            for row in entries.rows(
                session, after=None, limit=4, total=entries.total(session)
            )
        ]
    model_ids = [item_id for kind, item_id in rows if kind == BrowseKind.MODEL.value]
    group_ids = [
        item_id for kind, item_id in rows if kind == BrowseKind.MULTIPART.value
    ]
    models = (
        {
            model.id: thumb_url(model)
            for model in session.scalars(
                select(Model).options(lazyload("*")).where(col(Model.id).in_(model_ids))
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
