"""One Multipart Model out of what a Pending Import published.

Owns the decision of which Models belong together and what each one is in the set:
a separate file is a Part, and the print profiles of one design are alternatives of a
single Part unless the owner says they are different pieces. The set lives in the library and outlives the item, which only keeps
its ID so a later attempt extends that set instead of creating another.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import PurePosixPath

from sqlmodel import Session, col, select

from app.core.cancellation import OperationCancelled
from app.core.errors import OperationError
from app.core.logging import get_logger
from app.db.models import (
    CollectionRole,
    InboxGrouping,
    InboxItem,
    InboxItemResult,
    Model,
    MultipartModel,
    MultipartModelChoice,
    MultipartModelTagLink,
    MultipartPart,
    User,
)
from app.db.projections import content_changed
from app.db.scopes import live
from app.modules.identity import rbac
from app.modules.ingestion import batch_store
from app.modules.ingestion.batch_contracts import (
    BatchSupplement,
    FinalizationFailure,
    InboxBatch,
)
from app.modules.ingestion.batch_session import import_failure_code
from app.modules.ingestion.inbox import stored_data, views
from app.modules.ingestion.inbox.batch_import import InboxBatchImport
from app.modules.library import multipart_covers, multipart_models, taxonomy
from app.modules.library.edit_preconditions import EditKind, claim, etag
from app.modules.media.source_cover_processing import (
    SourceCoverProcessingError,
    process_source_cover_upload,
)
from app.schemas.editing import EditPrecondition
from app.schemas.multipart_models import MultipartChoiceWrite, MultipartPartWrite

logger = get_logger(__name__)

_MAX_PARTS = 100
_PART_LIMIT = "multipart_part_limit"
_MAX_PART_NAME = 128


@dataclass(frozen=True)
class _Member:
    model_id: int
    name: str
    is_alternative: bool


def group_imported(flow: InboxBatchImport) -> BatchSupplement | None:
    """Group what the item has published so far, when its owner asked for it.

    The Models are already in the library, so a failure here never undoes them: it is
    reported beside the files and leaves the item retryable.
    """
    if flow.context["grouping"] is InboxGrouping.SEPARATE:
        return None
    try:
        multipart_model_id = _save_set(flow)
        if multipart_model_id is None:
            return None
        _save_cover(flow, multipart_model_id)
    except OperationCancelled:
        raise
    except Exception as exc:
        reason = import_failure_code(exc)
        logger.warning("pending import %s was not grouped: %s", flow.item_id, reason)
        code = reason if reason == _PART_LIMIT else "pending_import_grouping_failed"
        with flow.factory.scoped_session() as session:
            row = flow.lock_authority(session)
            row.error_code = code
            session.add(row)
            name = _title(row)
            session.commit()
        return BatchSupplement(failures=(FinalizationFailure(name, code),))
    return BatchSupplement(multipart_model_id=multipart_model_id)


def _title(row: InboxItem) -> str:
    return " ".join((row.display_title or "").split()) or f"Import {row.id}"


def _published_names(flow: InboxBatchImport) -> dict[int, str]:
    """File name by Model for everything published over all the item's attempts."""
    names: dict[int, str] = {}
    after_id = 0
    while page := batch_store.results(
        InboxBatch(flow.item_id),
        limit=256,
        after_id=after_id,
        session_factory=flow.factory,
    ):
        for record in page:
            if record.model_id is not None:
                names.setdefault(record.model_id, record.spec.display_name)
        after_id = page[-1].id
    return names


def _members(
    session: Session, row: InboxItem, names: dict[int, str], grouping: InboxGrouping
) -> list[_Member]:
    """The published Models that are still in the library, in the captured order."""
    available = set(
        session.exec(
            select(Model.id).where(col(Model.id).in_(list(names)), live(Model))
        ).all()
    )
    profiles = stored_data.stored_manifest(row.manifest_json).get("profiles") or {}
    profile_models = set(
        session.exec(
            select(InboxItemResult.model_id).where(
                InboxItemResult.inbox_item_id == row.id,
                col(InboxItemResult.source_selection_id).in_(list(profiles)),
            )
        ).all()
    )
    return [
        _Member(
            model_id,
            name,
            grouping is InboxGrouping.MULTIPART and model_id in profile_models,
        )
        for model_id, name in names.items()
        if model_id in available
    ]


def _saved_set(session: Session, user: User, row: InboxItem) -> MultipartModel | None:
    """The set this item, or an earlier import of the same page, already made."""
    if row.resulting_multipart_model_id is not None:
        own = session.exec(
            select(MultipartModel).where(
                MultipartModel.id == row.resulting_multipart_model_id,
                live(MultipartModel),
            )
        ).first()
        if own is not None:
            return own
    if row.source_identity_key is None:
        return None
    earlier = session.exec(
        select(MultipartModel)
        .join(
            InboxItem,
            col(InboxItem.resulting_multipart_model_id) == col(MultipartModel.id),
        )
        .where(
            InboxItem.owner_user_id == row.owner_user_id,
            InboxItem.source_identity_key == row.source_identity_key,
            live(MultipartModel),
        )
        .order_by(col(InboxItem.id).desc())
        .limit(1)
    ).first()
    if earlier is None:
        return None
    role = rbac.effective_collection_role(session, user, earlier.collection_id)
    return earlier if rbac.role_allows(role, CollectionRole.EDIT) else None


def _part_name(value: str, taken: set[str]) -> str:
    """A readable Part name no other Part of the set uses."""
    base = " ".join(value.replace("_", " ").split())[:_MAX_PART_NAME] or "Part"
    candidate, number = base, 1
    while candidate.casefold() in taken:
        number += 1
        suffix = f" ({number})"
        candidate = base[: _MAX_PART_NAME - len(suffix)] + suffix
    taken.add(candidate.casefold())
    return candidate


def _new_parts(
    members: Iterable[_Member], title: str, taken: set[str]
) -> list[MultipartPartWrite]:
    """One Part per file, and one Part whose Choices are the alternatives."""
    members = list(members)
    alternatives = [
        MultipartChoiceWrite(model_id=member.model_id)
        for member in members
        if member.is_alternative
    ]
    parts = []
    if alternatives:
        parts.append(
            MultipartPartWrite(name=_part_name(title, taken), choices=alternatives)
        )
    parts.extend(
        MultipartPartWrite(
            name=_part_name(PurePosixPath(member.name).stem, taken),
            choices=[MultipartChoiceWrite(model_id=member.model_id)],
        )
        for member in members
        if not member.is_alternative
    )
    return parts


def _current_edit(saved: MultipartModel) -> EditPrecondition:
    """An edit of the set as it is now, so an editor open elsewhere has to reload."""
    assert saved.id is not None
    return EditPrecondition(
        if_match=etag(
            EditKind.MULTIPART, saved.id, saved.edit_version, saved.edit_epoch
        ),
        contract="conditional-v1",
    )


def _save_set(flow: InboxBatchImport) -> int | None:
    """Create or extend the set, together with the item's record of it."""
    names = _published_names(flow)
    with flow.factory.scoped_session() as session:
        row = flow.lock_authority(session)
        user = session.get(User, row.owner_user_id)
        if user is None or not user.is_active:
            raise OperationError("pending_import_owner_missing")
        members = _members(session, row, names, flow.context["grouping"])
        saved = _saved_set(session, user, row)
        if saved is None:
            if len(members) < 2:
                return None
            parts = _new_parts(members, _title(row), set())
            if len(parts) > _MAX_PARTS:
                raise OperationError(_PART_LIMIT)
            saved = multipart_models.create_composition_in_transaction(
                session,
                user,
                name=multipart_models.available_name(session, _title(row)),
                collection_id=row.target_collection_id,
                parts=parts,
            )
        else:
            _extend(session, user, saved, members, _title(row))
        assert saved.id is not None
        _add_tags(
            session, saved.id, stored_data.requested_tags(row.requested_tags_json)
        )
        row.resulting_multipart_model_id = saved.id
        session.add(row)
        session.commit()
        return row.resulting_multipart_model_id


def _extend(
    session: Session,
    user: User,
    saved: MultipartModel,
    members: list[_Member],
    title: str,
) -> None:
    """Add only the Models the set lacks; what its owner arranged stays as it is."""
    choices = session.exec(
        select(MultipartModelChoice).where(
            MultipartModelChoice.multipart_model_id == saved.id
        )
    ).all()
    present = {choice.model_id for choice in choices}
    missing = [member for member in members if member.model_id not in present]
    if not missing:
        return
    claim(session, user, saved, _current_edit(saved))
    interchangeable = {member.model_id for member in members if member.is_alternative}
    holders = {
        choice.multipart_part_id
        for choice in choices
        if choice.model_id in interchangeable
    }
    alternatives: dict[int, list[int]] = {}
    if len(holders) == 1:
        added = [member.model_id for member in missing if member.is_alternative]
        missing = [member for member in missing if not member.is_alternative]
        if added:
            alternatives[holders.pop()] = added
    names = session.exec(
        select(MultipartPart.name_key).where(
            MultipartPart.multipart_model_id == saved.id
        )
    ).all()
    multipart_models.append_composition_in_transaction(
        session,
        user,
        saved,
        _new_parts(missing, title, set(names)),
        alternatives=alternatives,
    )


def _add_tags(session: Session, multipart_model_id: int, names: list[str]) -> None:
    linked = set(
        session.exec(
            select(MultipartModelTagLink.tag_id).where(
                MultipartModelTagLink.multipart_model_id == multipart_model_id
            )
        ).all()
    )
    for tag in taxonomy.resolve_or_create_tags_in_transaction(session, names):
        if tag.id is not None and tag.id not in linked:
            session.add(
                MultipartModelTagLink(
                    multipart_model_id=multipart_model_id, tag_id=tag.id
                )
            )
    session.flush()
    content_changed(session, "multipart_model", [multipart_model_id])


def _save_cover(flow: InboxBatchImport, multipart_model_id: int) -> None:
    """Show the captured cover on a set that has none; an unusable image is skipped."""
    with flow.factory.scoped_session() as session:
        row = session.get(InboxItem, flow.item_id)
        saved = session.get(MultipartModel, multipart_model_id)
        if row is None or saved is None:
            raise OperationCancelled()
        if (
            saved.cover_filename is not None
            or saved.cover_image_url is not None
            or saved.cover_model_id is not None
        ):
            return
        user = session.get(User, row.owner_user_id)
        image = views.capture_thumbnail(session, row)
        if user is None or image is None:
            return
        try:
            processed = process_source_cover_upload(*image)
        except SourceCoverProcessingError:
            return

        def fence(current: Session) -> None:
            flow.lock_authority(current)

        multipart_covers.publish(
            session,
            user,
            saved,
            processed,
            _current_edit(saved),
            before_commit=fence,
        )
