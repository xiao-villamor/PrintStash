"""Which Model an uploaded file names when it is not its own."""

from __future__ import annotations

from typing import TYPE_CHECKING

from sqlmodel import Session, col, select

from app.db.models import File, FileType, InboxItemResult, Model
from app.db.scopes import live
from app.db.text_bounds import fits

if TYPE_CHECKING:
    from app.modules.ingestion.ingestion import StagedArtifact
    from app.modules.library.provenance import ProvenanceContext


def source_identity(
    session: Session,
    artifact: StagedArtifact,
    context: ProvenanceContext | None,
) -> tuple[str | None, str]:
    """The digest naming this file's Model when it is not its own, and the name.

    Keep the first committed mesh as the Model identity for this ZIP.

    Inbox acknowledges each member before committing the next one. Its receipts
    survive retries and are scoped to one selection, unlike a publication URL
    which can cover several independent archives. Each File keeps its own hash.
    """
    if artifact.file_type == FileType.GCODE and artifact.source_hash:
        return artifact.source_hash.lower(), artifact.model_name
    if (
        artifact.file_type != FileType.STL
        or context is None
        or context.manifest.source.provider != "printables"
        or context.container_entry_path is None
        or context.inbox_item_id is None
        or context.source_selection_id is None
    ):
        return None, artifact.model_name
    first = session.exec(
        select(Model.hash)
        .select_from(InboxItemResult)
        .join(File, col(File.id) == col(InboxItemResult.file_id))
        .join(Model, col(Model.id) == col(File.model_id))
        .where(
            InboxItemResult.inbox_item_id == context.inbox_item_id,
            InboxItemResult.source_selection_id == context.source_selection_id,
            InboxItemResult.model_id == File.model_id,
            File.file_type == FileType.STL,
            live(File),
            live(Model),
        )
        .order_by(col(InboxItemResult.id))
        .limit(1)
    ).first()
    title = context.manifest.source.fields.get("title")
    name = title.value.strip() if title else ""
    if not name or not fits(Model.name, name):
        name = artifact.model_name
    return first, name
