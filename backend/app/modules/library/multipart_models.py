"""Composition service for standalone multipart models.

Multipart models are references only.  They never own or move a Model's files,
revisions, thumbnails, or trash state.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from typing import NamedTuple

from sqlalchemy import case, func, or_, true
from sqlalchemy.orm import class_mapper, defer, lazyload
from sqlalchemy.sql import ColumnElement
from sqlmodel import Session, col, select
from sqlmodel.sql.expression import SelectOfScalar

import app.modules.library.model_views.projections as models_projections
from app.db.models import (
    SENTINEL_MODEL_HASH,
    Collection,
    CollectionRole,
    Document,
    File,
    FileRevisionStatus,
    FileType,
    Model,
    MultipartModel,
    MultipartModelChoice,
    MultipartModelStar,
    MultipartModelTagLink,
    MultipartPart,
    Tag,
    User,
)
from app.db.projections import content_changed
from app.db.scopes import live
from app.db.stored_ids import stored_id
from app.db.text_search import contains_text
from app.modules.identity import rbac
from app.modules.library import collection_tree
from app.modules.storage.storage_deletion import (
    PreparedOwnedDeletion,
    enqueue_prepared_owned_deletion,
)
from app.schemas.documents import DocumentListItem
from app.schemas.multipart_models import (
    MultipartChoiceWrite,
    MultipartMemberRead,
    MultipartModelListItem,
    MultipartModelRead,
    MultipartPartRead,
    MultipartPartWrite,
)


class MultipartModelError(ValueError):
    """A validation failure that maps to a stable API error code."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def _collection_path(session: Session, collection_id: int | None) -> str | None:
    if collection_id is None:
        return None
    collection = session.get(Collection, collection_id)
    return collection.path if collection is not None else None


def _guides(
    session: Session, user: User, multipart_model_id: int
) -> list[DocumentListItem]:
    rows = session.exec(
        select(Document, col(Collection.path), col(Collection.deleted_at))
        .outerjoin(Collection, col(Collection.id) == col(Document.collection_id))
        .options(defer(class_mapper(Document).get_property("body").class_attribute))
        .where(Document.multipart_model_id == multipart_model_id, live(Document))
        .order_by(col(Document.updated_at).desc(), col(Document.id).desc())
    ).all()
    paths = {
        row.collection_id: path
        for row, path, deleted in rows
        if row.collection_id is not None and path is not None and deleted is None
    }
    roles = (
        rbac.effective_roles_for_paths(session, user, paths.items()) if paths else {}
    )
    return [
        DocumentListItem(
            edit_epoch=row.edit_epoch,
            edit_version=row.edit_version,
            id=int(row.id),
            name=row.name,
            kind=row.kind,
            collection=path,
            collection_id=row.collection_id,
            multipart_model_id=row.multipart_model_id,
            model_id=row.model_id,
            filename=row.filename,
            effective_role=CollectionRole.ADMIN
            if user.is_superuser
            else roles.get(row.collection_id),
            updated_at=row.updated_at,
        )
        for row, path, _ in rows
        if row.id is not None
    ]


def _tag_names(session: Session, multipart_model_id: int) -> list[str]:
    return list(
        session.exec(
            select(Tag.name)
            .join(
                MultipartModelTagLink, col(MultipartModelTagLink.tag_id) == col(Tag.id)
            )
            .where(
                MultipartModelTagLink.multipart_model_id == multipart_model_id,
                live(Tag),
            )
            .order_by(col(Tag.name).asc())
        ).all()
    )


class _FileCounts(NamedTuple):
    sources: int = 0
    gcode: int = 0
    known_good: int = 0


def _file_counts(
    session: Session, model_ids: list[int] | SelectOfScalar[int]
) -> dict[int, _FileCounts]:
    counts: dict[int, _FileCounts] = defaultdict(_FileCounts)
    if isinstance(model_ids, list) and not model_ids:
        return counts
    rows = session.exec(
        select(
            File.model_id,
            File.file_type,
            func.count(col(File.id)),
            func.sum(
                case(
                    (col(File.revision_status) == FileRevisionStatus.KNOWN_GOOD, 1),
                    else_=0,
                )
            ),
        )
        .where(col(File.model_id).in_(model_ids), live(File))
        .group_by(col(File.model_id), col(File.file_type))
    ).all()
    for model_id, file_type, count, known_good in rows:
        so_far = counts[int(model_id)]
        counts[int(model_id)] = (
            so_far._replace(gcode=int(count), known_good=int(known_good or 0))
            if file_type == FileType.GCODE
            else so_far._replace(sources=so_far.sources + int(count))
        )
    return counts


def _member_read(
    model: Model | None,
    *,
    model_id: int,
    counts: dict[int, _FileCounts],
    choice: MultipartModelChoice | None = None,
    live_source_ids: set[int] | None = None,
) -> MultipartMemberRead:
    """Return full metadata only when the caller can read a live Model."""
    if model is None or model.deleted_at is not None:
        return MultipartMemberRead(
            id=model_id,
            choice_id=choice.id if choice is not None else None,
            available=False,
        )
    if (
        choice is not None
        and choice.source_file_id is not None
        and live_source_ids is not None
        and choice.source_file_id not in live_source_ids
    ):
        # Keep the grouping reference so restoring its pinned Artifact makes
        # the choice available again, but never present a trashed file as usable.
        return MultipartMemberRead(
            id=model_id,
            choice_id=choice.id,
            available=False,
        )
    files = counts[model_id]
    return MultipartMemberRead(
        id=model_id,
        choice_id=choice.id if choice is not None else None,
        legacy_label=getattr(choice, "label", None),
        source_file_id=getattr(choice, "source_file_id", None),
        name=model.name,
        slug=model.slug,
        thumbnail_url=models_projections.thumb_url(model),
        source_file_count=files.sources,
        gcode_revision_count=files.gcode,
        known_good_revision_count=files.known_good,
        available=True,
    )


def _parts(
    session: Session, user: User, multipart_model_id: int
) -> tuple[list[MultipartPartRead], int]:
    parts = session.exec(
        select(MultipartPart)
        .where(MultipartPart.multipart_model_id == multipart_model_id)
        .order_by(col(MultipartPart.sort_order).asc(), col(MultipartPart.id).asc())
    ).all()
    choices = session.exec(
        select(MultipartModelChoice)
        .where(MultipartModelChoice.multipart_model_id == multipart_model_id)
        .order_by(
            col(MultipartModelChoice.multipart_part_id).asc(),
            col(MultipartModelChoice.sort_order).asc(),
            col(MultipartModelChoice.id).asc(),
        )
    ).all()
    scope = MultipartModelChoice.multipart_model_id == multipart_model_id
    member_ids = select(MultipartModelChoice.model_id).where(scope)
    visible = (
        select(Model)
        .options(lazyload("*"))
        .where(col(Model.id).in_(member_ids), live(Model))
    )
    if not user.is_superuser:
        visible = visible.where(
            col(Model.collection_id).in_(
                rbac.accessible_collection_ids_stmt(session, user)
            )
        )
    models = {row.id: row for row in session.exec(visible)}
    counts = _file_counts(session, member_ids)
    pinned_ids = select(MultipartModelChoice.source_file_id).where(scope)
    live_source_ids = (
        set(
            session.exec(
                select(File.id).where(col(File.id).in_(pinned_ids), live(File))
            )
        )
        if any(choice.source_file_id is not None for choice in choices)
        else set()
    )
    by_part: dict[int, list[MultipartMemberRead]] = defaultdict(list)
    for choice in choices:
        by_part[int(choice.multipart_part_id)].append(
            _member_read(
                models.get(choice.model_id),
                model_id=choice.model_id,
                counts=counts,
                choice=choice,
                live_source_ids=live_source_ids,
            )
        )
    result = [
        MultipartPartRead(
            id=int(part.id),
            name=part.name,
            quantity=part.quantity,
            sort_order=part.sort_order,
            models=by_part[int(part.id)],
        )
        for part in parts
        if part.id is not None
    ]
    return result, len({choice.model_id for choice in choices})


def _starred_ids(
    session: Session, user: User, aggregate_ids: Iterable[int]
) -> set[int]:
    ids = list(aggregate_ids)
    if not ids or user.id is None:
        return set()
    return set(
        session.exec(
            select(MultipartModelStar.multipart_model_id).where(
                MultipartModelStar.user_id == user.id,
                col(MultipartModelStar.multipart_model_id).in_(ids),
            )
        ).all()
    )


def _list_item(
    session: Session,
    user: User,
    aggregate: MultipartModel,
    *,
    starred: bool,
    labels: dict[str, str],
    parts: list[MultipartPartRead],
    model_count: int,
    guides: list[DocumentListItem],
) -> MultipartModelListItem:
    """One list row; *labels* are the page's collection labels, resolved once."""
    aggregate_id = stored_id(aggregate)
    collection = _collection_path(session, aggregate.collection_id)
    readable_members = [
        member for part in parts for member in part.models if member.available
    ]
    selected_cover = next(
        (
            member
            for member in readable_members
            if member.id == aggregate.cover_model_id
        ),
        None,
    )
    fallback_cover = next(
        (member.thumbnail_url for member in readable_members if member.thumbnail_url),
        None,
    )
    return MultipartModelListItem(
        edit_epoch=aggregate.edit_epoch,
        edit_version=aggregate.edit_version,
        id=aggregate_id,
        name=aggregate.name,
        slug=aggregate.slug,
        description=aggregate.description,
        collection=collection,
        collection_id=aggregate.collection_id,
        collection_label=labels.get(collection) if collection is not None else None,
        part_count=len(parts),
        available_part_count=sum(
            any(member.available for member in part.models) for part in parts
        ),
        model_count=model_count,
        guide_count=len(guides),
        cover_model_id=aggregate.cover_model_id,
        cover_image_url=aggregate.cover_image_url,
        cover_image_uploaded=aggregate.cover_filename is not None,
        cover_thumbnail_url=(
            (
                f"/api/v1/multipart-models/{aggregate.id}/cover/content"
                f"?v={aggregate.cover_filename}"
                if aggregate.cover_filename is not None
                else None
            )
            or aggregate.cover_image_url
            or (
                selected_cover.thumbnail_url
                if selected_cover is not None and selected_cover.thumbnail_url
                else fallback_cover
            )
        ),
        member_model_ids=sorted({member.id for member in readable_members}),
        tags=_tag_names(session, aggregate_id),
        starred=starred,
        effective_role=rbac.effective_collection_role(
            session, user, aggregate.collection_id
        ),
        updated_at=aggregate.updated_at,
    )


def read(session: Session, user: User, aggregate: MultipartModel) -> MultipartModelRead:
    aggregate_id = stored_id(aggregate)
    parts, model_count = _parts(session, user, aggregate_id)
    guides = _guides(session, user, aggregate_id)
    item = _list_item(
        session,
        user,
        aggregate,
        parts=parts,
        model_count=model_count,
        guides=guides,
        starred=aggregate_id in _starred_ids(session, user, [aggregate_id]),
        labels=collection_tree.collection_labels(
            session, user, [_collection_path(session, aggregate.collection_id)]
        ),
    )
    return MultipartModelRead(
        **item.model_dump(),
        created_at=aggregate.created_at,
        parts=parts,
        guides=guides,
    )


def list_visible(
    session: Session,
    user: User,
    *,
    collection: str | None = None,
    direct: bool = False,
    query: str | None = None,
    tag_slugs: list[str] | None = None,
    favorites: bool = False,
    limit: int = 100,
    offset: int = 0,
) -> list[MultipartModelListItem]:
    stmt = select(MultipartModel).where(live(MultipartModel))
    if collection:
        path = collection.strip().strip("/").lower()
        if direct:
            ids = select(Collection.id).where(Collection.path == path)
        else:
            ids = select(Collection.id).where(
                (col(Collection.path) == path)
                | col(Collection.path).startswith(path + "/")
            )
        stmt = stmt.where(col(MultipartModel.collection_id).in_(ids))
    elif direct:
        stmt = stmt.where(col(MultipartModel.collection_id).is_(None))
    if not user.is_superuser:
        stmt = stmt.where(
            col(MultipartModel.collection_id).in_(
                rbac.accessible_collection_ids_stmt(session, user)
            )
        )
    if query and (needle := query.strip()):
        stmt = stmt.where(contains_text(col(MultipartModel.name), needle))
    for tag_slug in tag_slugs or []:
        matching_ids = (
            select(MultipartModelTagLink.multipart_model_id)
            .join(Tag, col(Tag.id) == col(MultipartModelTagLink.tag_id))
            .where(Tag.slug == tag_slug, live(Tag))
        )
        stmt = stmt.where(col(MultipartModel.id).in_(matching_ids))
    if favorites:
        starred_ids = select(MultipartModelStar.multipart_model_id).where(
            MultipartModelStar.user_id == user.id
        )
        stmt = stmt.where(col(MultipartModel.id).in_(starred_ids))
    rows = session.exec(
        stmt.order_by(
            col(MultipartModel.updated_at).desc(), col(MultipartModel.id).desc()
        )
        .offset(offset)
        .limit(limit)
    ).all()
    # The standalone collection list shows guides owned by the aggregate.
    # Its fallback cover follows the user-selected ordering of Parts.
    visible = rbac.accessible_collection_ids_stmt(session, user)
    return _card_items(
        session,
        user,
        rows,
        guide_scope=true(),
        member_scope=true()
        if user.is_superuser
        else col(Model.collection_id).in_(visible),
        order_by_part_position=True,
    )


def read_items_by_ids(
    session: Session, user: User, ids: list[int]
) -> list[MultipartModelListItem]:
    """Project one bounded card page with a fixed number of SQL statements.

    Member authorization remains in SQL; a private member never supplies a
    cover, member identity or structured filter match. Full composition is a
    detail concern, so this does not download every Part just to count cards.
    """
    if not ids:
        return []

    visible = rbac.accessible_collection_ids_stmt(session, user)
    allowed = rbac.live_folder_scope(col(MultipartModel.collection_id), user, visible)
    rows = list(
        session.exec(
            select(MultipartModel).where(
                col(MultipartModel.id).in_(ids), allowed, live(MultipartModel)
            )
        )
    )
    guide_scope = rbac.live_folder_scope(col(Document.collection_id), user, visible)
    member_scope = rbac.live_folder_scope(col(Model.collection_id), user, visible)
    return _card_items(
        session,
        user,
        rows,
        guide_scope=guide_scope,
        member_scope=member_scope,
        order_by_part_position=False,
    )


def _tags_by_set(session: Session, ids: list[int]) -> dict[int, list[str]]:
    tags: dict[int, list[str]] = defaultdict(list)
    for group_id, name in session.exec(
        select(col(MultipartModelTagLink.multipart_model_id), col(Tag.name))
        .join(Tag, col(Tag.id) == col(MultipartModelTagLink.tag_id))
        .where(col(MultipartModelTagLink.multipart_model_id).in_(ids), live(Tag))
        .order_by(col(Tag.name))
    ):
        tags[group_id].append(name)
    return tags


def _card_items(
    session: Session,
    user: User,
    rows: Sequence[MultipartModel],
    *,
    guide_scope: ColumnElement[bool],
    member_scope: ColumnElement[bool],
    order_by_part_position: bool,
) -> list[MultipartModelListItem]:
    ids = [stored_id(row) for row in rows]
    if not ids:
        return []
    paths = dict(
        session.exec(
            select(col(Collection.id), col(Collection.path)).where(
                col(Collection.id).in_(
                    select(col(MultipartModel.collection_id)).where(
                        col(MultipartModel.id).in_(ids)
                    )
                )
            )
        ).all()
    )
    labels = collection_tree.collection_labels(session, user, paths.values())
    roles = rbac.effective_roles_for_collections(
        session, user, (row.collection_id for row in rows)
    )
    starred = _starred_ids(session, user, ids)
    parts = dict(
        session.exec(
            select(col(MultipartPart.multipart_model_id), func.count())
            .where(col(MultipartPart.multipart_model_id).in_(ids))
            .group_by(col(MultipartPart.multipart_model_id))
        ).all()
    )
    counts = dict(
        session.exec(
            select(
                col(MultipartModelChoice.multipart_model_id),
                func.count(func.distinct(col(MultipartModelChoice.model_id))),
            )
            .where(col(MultipartModelChoice.multipart_model_id).in_(ids))
            .group_by(col(MultipartModelChoice.multipart_model_id))
        ).all()
    )
    guides = dict(
        session.exec(
            select(col(Document.multipart_model_id), func.count())
            .where(
                col(Document.multipart_model_id).in_(ids), live(Document), guide_scope
            )
            .group_by(col(Document.multipart_model_id))
        ).all()
    )
    tags = _tags_by_set(session, ids)
    source_is_live = or_(
        col(MultipartModelChoice.source_file_id).is_(None),
        col(MultipartModelChoice.source_file_id).in_(
            select(col(File.id)).where(live(File))
        ),
    )
    members: dict[int, dict[int, Model]] = defaultdict(dict)
    available_parts: dict[int, set[int]] = defaultdict(set)
    first_thumbnail: dict[int, str] = {}
    in_shown_sets = col(MultipartModelChoice.multipart_model_id).in_(ids)
    choices = (
        select(
            col(MultipartModelChoice.multipart_model_id),
            col(MultipartModelChoice.multipart_part_id),
            Model,
        )
        .join(Model, col(Model.id) == col(MultipartModelChoice.model_id))
        .where(
            in_shown_sets,
            col(Model.id).in_(
                select(col(MultipartModelChoice.model_id)).where(in_shown_sets)
            ),
            live(Model),
            member_scope,
            source_is_live,
        )
        .options(
            models_projections.lazy_model_tags(),
            lazyload(
                class_mapper(Model).get_property("collection_rel").class_attribute
            ),
        )
    )
    if order_by_part_position:
        choices = choices.join(
            MultipartPart,
            col(MultipartPart.id) == col(MultipartModelChoice.multipart_part_id),
        ).order_by(col(MultipartPart.sort_order))
    choices = choices.order_by(
        col(MultipartModelChoice.multipart_part_id),
        col(MultipartModelChoice.sort_order),
        col(MultipartModelChoice.id),
    )
    for group_id, part_id, model in session.exec(choices):
        available_parts[group_id].add(part_id)
        members[group_id][stored_id(model)] = model
        thumbnail = models_projections.thumb_url(model)
        if thumbnail is not None:
            first_thumbnail.setdefault(group_id, thumbnail)
    output = []
    for row in rows:
        group_id = stored_id(row)
        member_map = members[group_id]
        cover = member_map.get(row.cover_model_id)
        cover_thumbnail = (
            models_projections.thumb_url(cover) if cover is not None else None
        )
        path = paths.get(row.collection_id)
        uploaded = (
            f"/api/v1/multipart-models/{group_id}/cover/content?v={row.cover_filename}"
            if row.cover_filename is not None
            else None
        )
        output.append(
            MultipartModelListItem(
                edit_epoch=row.edit_epoch,
                edit_version=row.edit_version,
                id=group_id,
                name=row.name,
                slug=row.slug,
                description=row.description,
                collection=path,
                collection_id=row.collection_id,
                collection_label=labels.get(path) if path is not None else None,
                part_count=parts.get(group_id, 0),
                available_part_count=len(available_parts[group_id]),
                model_count=counts.get(group_id, 0),
                guide_count=guides.get(group_id, 0),
                cover_model_id=row.cover_model_id,
                cover_image_url=row.cover_image_url,
                cover_image_uploaded=row.cover_filename is not None,
                cover_thumbnail_url=uploaded
                or row.cover_image_url
                or cover_thumbnail
                or first_thumbnail.get(group_id),
                member_model_ids=sorted(member_map),
                tags=tags[group_id],
                starred=group_id in starred,
                effective_role=roles[row.collection_id],
                updated_at=row.updated_at,
            )
        )
    return output


def _choice_inputs(part: MultipartPartWrite) -> list[MultipartChoiceWrite]:
    """Read the current contract, accepting the pre-identity compatibility shape."""
    if part.choices is not None:
        return part.choices
    if part.model_ids is not None:
        return [MultipartChoiceWrite(model_id=model_id) for model_id in part.model_ids]
    raise MultipartModelError("multipart_part_requires_model")


def _prepare_parts(
    session: Session,
    user: User,
    aggregate: MultipartModel,
    requested: list[MultipartPartWrite],
) -> tuple[
    list[tuple[str, list[tuple[int, int | None]]]], dict[int, MultipartModelChoice]
]:
    """Validate a complete replacement without changing the session state."""
    names: set[str] = set()
    requested_rows: list[tuple[str, list[tuple[int, int | None]]]] = []
    member_ids: list[int] = []
    choice_ids: list[int] = []
    for part in requested:
        name = " ".join(part.name.split())
        key = name.casefold()
        if not name or key in names:
            raise MultipartModelError("multipart_part_name_duplicate")
        names.add(key)
        choices = _choice_inputs(part)
        normalized: list[tuple[int, int | None]] = []
        for choice in choices:
            model_id = int(choice.model_id)
            choice_id = int(choice.choice_id) if choice.choice_id is not None else None
            if choice_id is not None and choice_id in choice_ids:
                raise MultipartModelError("multipart_model_duplicate_member")
            choice_ids.extend([choice_id] if choice_id is not None else [])
            normalized.append((model_id, choice_id))
            member_ids.append(model_id)
        requested_rows.append((name, normalized))

    existing = session.exec(
        select(MultipartModelChoice).where(
            MultipartModelChoice.multipart_model_id == aggregate.id
        )
    ).all()
    existing_by_id = {
        int(choice.id): choice for choice in existing if choice.id is not None
    }
    for model_id, choice_id in [
        item for _, choices in requested_rows for item in choices
    ]:
        if choice_id is not None:
            old = existing_by_id.get(choice_id)
            if old is None or old.model_id != model_id:
                raise MultipartModelError("multipart_choice_not_found")

    # Existing choices may be echoed by an editor that cannot read their Model.
    # Only genuinely new choices must pass the live/readable Model check.
    new_member_ids = {
        model_id
        for _, choices in requested_rows
        for model_id, choice_id in choices
        if choice_id is None
    }
    models = (
        session.exec(
            select(Model).where(col(Model.id).in_(new_member_ids), live(Model))
        ).all()
        if new_member_ids
        else []
    )
    by_id = {int(model.id): model for model in models if model.id is not None}
    if len(by_id) != len(new_member_ids):
        raise MultipartModelError("multipart_model_member_not_found")
    roles = rbac.effective_roles_for_collections(
        session, user, (model.collection_id for model in models)
    )
    if any(
        not rbac.role_allows(roles.get(model.collection_id), CollectionRole.VIEW)
        for model in models
    ):
        raise MultipartModelError("collection_permission_denied")

    # A Model may occur more than once only when each occurrence is an
    # explicitly preserved legacy file-pinned choice. New duplicate references
    # remain an error, while old data can be edited without collapsing options.
    occurrences: dict[int, list[int | None]] = defaultdict(list)
    for _, choices in requested_rows:
        for model_id, choice_id in choices:
            occurrences[model_id].append(choice_id)
    for _model_id, ids in occurrences.items():
        if len(ids) > 1:
            old_rows = []
            for choice_id in ids:
                if choice_id is None:
                    raise MultipartModelError("multipart_model_duplicate_member")
                old_rows.append(existing_by_id[choice_id])
            source_ids = [getattr(row, "source_file_id", None) for row in old_rows]
            if any(source_id is None for source_id in source_ids) or len(
                source_ids
            ) != len(set(source_ids)):
                raise MultipartModelError("multipart_model_duplicate_member")
    return requested_rows, existing_by_id


def _apply_parts(
    session: Session,
    aggregate: MultipartModel,
    prepared: tuple[
        list[tuple[str, list[tuple[int, int | None]]]], dict[int, MultipartModelChoice]
    ],
    *,
    quantities: list[int],
) -> None:
    """Store the requested parts in the existing rows, by position.

    Deleting a part row deletes its choices in the database. The rows left over
    therefore go last, when the kept choices belong to the parts that hold them.
    """
    requested_rows, existing_by_id = prepared
    existing_parts = session.exec(
        select(MultipartPart)
        .where(MultipartPart.multipart_model_id == aggregate.id)
        .order_by(col(MultipartPart.sort_order).asc(), col(MultipartPart.id).asc())
    ).all()
    used_choice_ids = {
        choice_id
        for _, choices in requested_rows
        for _, choice_id in choices
        if choice_id is not None
    }
    for choice_id, choice in existing_by_id.items():
        if choice_id not in used_choice_ids:
            session.delete(choice)
    session.flush()

    # Move existing rows through a temporary namespace to avoid transient
    # unique(sort_order/name_key) collisions while reordering an edit.
    for part in existing_parts:
        part.sort_order = -(int(part.id or 1))
        part.name_key = f"__pending_part_{int(part.id or 1)}"
        session.add(part)
    for choice in existing_by_id.values():
        if choice.id in used_choice_ids:
            choice.sort_order = -(int(choice.id or 1))
            session.add(choice)
    session.flush()

    for part_order, (name, choices) in enumerate(requested_rows):
        if part_order < len(existing_parts):
            part_row = existing_parts[part_order]
        else:
            part_row = MultipartPart(
                multipart_model_id=stored_id(aggregate),
                name=f"__pending_part_{part_order}",
                name_key=f"__pending_part_{part_order}",
                sort_order=part_order,
            )
            session.add(part_row)
            session.flush()
        part_row.quantity = quantities[part_order]
        part_row.name = name
        part_row.name_key = name.casefold()
        part_row.sort_order = part_order
        session.add(part_row)
        session.flush()
        assert part_row.id is not None
        for choice_order, (model_id, choice_id) in enumerate(choices):
            choice_row = (
                existing_by_id.get(choice_id) if choice_id is not None else None
            )
            if choice_row is None:
                choice_row = MultipartModelChoice(
                    multipart_model_id=stored_id(aggregate),
                    multipart_part_id=int(part_row.id),
                    model_id=model_id,
                )
            else:
                choice_row.multipart_part_id = int(part_row.id)
            choice_row.sort_order = choice_order
            session.add(choice_row)
    session.flush()
    for surplus in existing_parts[len(requested_rows) :]:
        session.delete(surplus)
    session.flush()


def append_composition_in_transaction(
    session: Session,
    user: User,
    aggregate: MultipartModel,
    additions: list[MultipartPartWrite],
    *,
    alternatives: Mapping[int, Sequence[int]] | None = None,
) -> MultipartModel:
    """Append reviewed parts while retaining every current Choice identity.

    Resolve current composition under the owner's row lock. The caller supplies
    additions only; it cannot remove or replace existing choices via this seam.
    ``alternatives`` adds Models as further Choices of an existing part, by part id.
    Duplicate names/members are validated by the normal complete-save contract.
    """
    session.exec(
        select(MultipartModel)
        .where(MultipartModel.id == aggregate.id, live(MultipartModel))
        .with_for_update()
    ).one()
    parts = session.exec(
        select(MultipartPart)
        .where(MultipartPart.multipart_model_id == aggregate.id)
        .order_by(col(MultipartPart.sort_order), col(MultipartPart.id))
    ).all()
    choices = session.exec(
        select(MultipartModelChoice)
        .where(MultipartModelChoice.multipart_model_id == aggregate.id)
        .order_by(col(MultipartModelChoice.sort_order), col(MultipartModelChoice.id))
    ).all()
    by_part: dict[int, list[MultipartChoiceWrite]] = defaultdict(list)
    for choice in choices:
        by_part[choice.multipart_part_id].append(
            MultipartChoiceWrite(model_id=choice.model_id, choice_id=choice.id)
        )
    if len(parts) + len(additions) > 100:
        raise MultipartModelError("multipart_part_limit")
    if any(
        choice.choice_id is not None
        for part in additions
        for choice in _choice_inputs(part)
    ):
        raise MultipartModelError("multipart_append_requires_new_choice")
    for part_id, model_ids in (alternatives or {}).items():
        by_part[part_id].extend(
            MultipartChoiceWrite(model_id=model_id) for model_id in model_ids
        )
    preserved = [
        MultipartPartWrite(
            name=part.name, quantity=part.quantity, choices=by_part[stored_id(part)]
        )
        for part in parts
    ]
    return save_in_transaction(session, user, aggregate, [*preserved, *additions])


def save_in_transaction(
    session: Session,
    user: User,
    aggregate: MultipartModel,
    requested: list[MultipartPartWrite],
    *,
    name: str | None = None,
    slug: str | None = None,
    description: str | None = None,
    description_set: bool = False,
    collection_id: int | None = None,
    collection_set: bool = False,
    cover_model_id: int | None = None,
    cover_model_set: bool = False,
    cover_image_url: str | None = None,
    cover_image_set: bool = False,
) -> MultipartModel:
    """Validate and persist metadata plus composition in one transaction."""
    prepared = _prepare_parts(session, user, aggregate, requested)
    if name is not None:
        aggregate.name = name
    if slug is not None:
        aggregate.slug = slug
    if description_set:
        aggregate.description = description
    if collection_set:
        aggregate.collection_id = collection_id
    if cover_image_set:
        aggregate.cover_image_url = cover_image_url
    requested_model_ids = {
        model_id for _, choices in prepared[0] for model_id, _choice_id in choices
    }
    if cover_model_set:
        if cover_model_id is not None and cover_model_id not in requested_model_ids:
            raise MultipartModelError("multipart_cover_requires_member")
        aggregate.cover_model_id = cover_model_id
    elif aggregate.cover_model_id not in requested_model_ids:
        aggregate.cover_model_id = None
    _apply_parts(
        session, aggregate, prepared, quantities=[part.quantity for part in requested]
    )
    aggregate.updated_by = user.id
    from app.core.time import utcnow

    aggregate.updated_at = utcnow()
    session.add(aggregate)
    session.flush()
    content_changed(session, "multipart_model", [aggregate.id])
    return aggregate


def save(
    session: Session,
    user: User,
    aggregate: MultipartModel,
    requested: list[MultipartPartWrite],
    *,
    name: str | None = None,
    slug: str | None = None,
    description: str | None = None,
    description_set: bool = False,
    collection_id: int | None = None,
    collection_set: bool = False,
    cover_model_id: int | None = None,
    cover_model_set: bool = False,
    cover_image_url: str | None = None,
    cover_image_set: bool = False,
    cover_retirement: PreparedOwnedDeletion | None = None,
) -> MultipartModelRead:
    """Validate and commit a composition through the transactional owner."""
    save_in_transaction(
        session,
        user,
        aggregate,
        requested,
        name=name,
        slug=slug,
        description=description,
        description_set=description_set,
        collection_id=collection_id,
        collection_set=collection_set,
        cover_model_id=cover_model_id,
        cover_model_set=cover_model_set,
        cover_image_url=cover_image_url,
        cover_image_set=cover_image_set,
    )
    session.flush()
    if cover_retirement is not None:
        enqueue_prepared_owned_deletion(session, cover_retirement, required_proof=True)
    session.commit()
    session.refresh(aggregate)
    return read(session, user, aggregate)


def replace_parts(
    session: Session,
    user: User,
    aggregate: MultipartModel,
    requested: list[MultipartPartWrite],
) -> MultipartModelRead:
    return save(session, user, aggregate, requested)


def candidates(
    session: Session,
    user: User,
    *,
    query: str | None = None,
    limit: int = 100,
    offset: int = 0,
    collection: str | None = None,
    direct: bool = False,
) -> list[MultipartMemberRead]:
    stmt = select(Model).where(live(Model), Model.hash != SENTINEL_MODEL_HASH)
    if collection:
        path = collection.strip().strip("/").lower()
        collections = select(Collection.id).where(live(Collection))
        if direct:
            collections = collections.where(Collection.path == path)
        else:
            collections = collections.where(
                (col(Collection.path) == path)
                | col(Collection.path).startswith(path + "/", autoescape=True)
            )
        stmt = stmt.where(col(Model.collection_id).in_(collections))
    elif direct:
        stmt = stmt.where(col(Model.collection_id).is_(None))
    if not user.is_superuser:
        stmt = stmt.where(
            col(Model.collection_id).in_(
                rbac.accessible_collection_ids_stmt(session, user, CollectionRole.VIEW)
            )
        )
    if query and (needle := query.strip()):
        stmt = stmt.where(contains_text(col(Model.name), needle))
    rows = session.exec(
        stmt.order_by(col(Model.name).asc(), col(Model.id).asc())
        .offset(offset)
        .limit(limit)
    ).all()
    counts = _file_counts(
        session, [int(model.id) for model in rows if model.id is not None]
    )
    return [
        _member_read(
            model,
            model_id=int(model.id),
            counts=counts,
        )
        for model in rows
        if model.id is not None
    ]


def _slug_of(name: str) -> str:
    from printstash_core.files import bounded_slug, slugify

    from app.db.text_bounds import column_length

    return bounded_slug(slugify(name), column_length(MultipartModel.slug))


def _slug_taken(session: Session, slug: str) -> bool:
    return (
        session.exec(
            select(MultipartModel.id).where(MultipartModel.slug == slug)
        ).first()
        is not None
    )


def available_name(session: Session, name: str) -> str:
    """``name``, or its first numbered variant no Multipart Model holds, trash included."""
    base = " ".join(name.split())[:255]
    candidate, number = base, 1
    while _slug_taken(session, _slug_of(candidate)):
        number += 1
        suffix = f" ({number})"
        candidate = base[: 255 - len(suffix)] + suffix
    return candidate


def create_composition_in_transaction(
    session: Session,
    user: User,
    *,
    name: str,
    collection_id: int | None,
    parts: list[MultipartPartWrite],
) -> MultipartModel:
    """Create a reference-only composition; the command caller owns the commit."""
    normalized = " ".join(name.split())
    if not normalized or len(normalized) > 255:
        raise MultipartModelError("name_required")
    if collection_id is not None:
        collection = session.exec(
            select(Collection).where(Collection.id == collection_id, live(Collection))
        ).first()
        if collection is None:
            raise MultipartModelError("collection_not_found")
    rbac.require_collection_role(session, user, collection_id, CollectionRole.EDIT)
    slug = _slug_of(normalized)
    if _slug_taken(session, slug):
        raise MultipartModelError("multipart_model_slug_exists")
    aggregate = MultipartModel(
        name=normalized,
        slug=slug,
        collection_id=collection_id,
        created_by=user.id,
        updated_by=user.id,
    )
    # Validate the members before adding even an empty composition.
    _prepare_parts(session, user, aggregate, parts)
    session.add(aggregate)
    session.flush()
    return save_in_transaction(session, user, aggregate, parts)
