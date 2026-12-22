"""Who may act on a Pending Import, a capture slot or a destination.

Owns the authority checks that every read and write of this family starts with.
"""

from __future__ import annotations

from sqlmodel import Session

from app.core.errors import ErrorKind, OperationError
from app.db.models import CaptureUploadSlot, Collection, CollectionRole, InboxItem, User
from app.modules.identity import rbac


def require_visible(session: Session, user: User, item_id: int) -> InboxItem:
    row = session.get(InboxItem, item_id)
    if row is None or (not user.is_superuser and row.owner_user_id != user.id):
        raise OperationError("pending_import_not_found", kind=ErrorKind.NOT_FOUND)
    return row


def require_capture_slot(
    session: Session, user: User, slot_id: str
) -> CaptureUploadSlot:
    slot = session.get(CaptureUploadSlot, slot_id)
    if slot is None:
        raise OperationError("capture_upload_slot_not_found", kind=ErrorKind.NOT_FOUND)
    row = session.get(InboxItem, slot.inbox_item_id)
    if row is None or (not user.is_superuser and row.owner_user_id != user.id):
        raise OperationError("capture_upload_slot_not_found", kind=ErrorKind.NOT_FOUND)
    return slot


def require_target(session: Session, user: User, collection_id: int | None) -> None:
    if collection_id is None:
        if not user.is_superuser:
            raise OperationError(
                "root_collection_admin_required", kind=ErrorKind.FORBIDDEN
            )
        return
    rbac.require_collection_role(session, user, collection_id, CollectionRole.EDIT)
    collection = session.get(Collection, collection_id)
    if collection is None or collection.deleted_at is not None:
        raise OperationError("collection_not_found", kind=ErrorKind.NOT_FOUND)
