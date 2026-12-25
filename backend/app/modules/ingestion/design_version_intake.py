"""Publishing uploaded geometry as a new Design Version of a Model."""

from pathlib import Path

from sqlmodel import Session

from app.core.cancellation import checkpoint
from app.core.errors import OperationError
from app.db.models import SUFFIX_TO_FILE_TYPE, File, Model
from app.modules.ingestion.ingestion import (
    ArtifactCommand,
    persist_artifact,
    resolve_write_target,
)
from app.modules.library.design_versions import NewDesign
from app.modules.storage.hashing import sha256_file
from app.modules.storage.storage_backend.contracts import StagedRemoteObject


def add_design_version_to_model(
    *,
    session: Session,
    model: Model,
    staged_path: Path,
    original_filename: str,
    parent_ids: tuple[int, ...],
    label: str | None,
    notes: str | None,
    created_by: int | None,
    ingestion_key: str,
    staged_origin: StagedRemoteObject | None = None,
) -> File:
    """Publish a new Design Version whose primary file is the staged geometry.

    The version, its ancestry, its source identity and the File commit in one
    transaction, so no reader sees a version without its geometry. The active
    version is left alone: only an explicit activation changes it.
    """
    assert model.id is not None
    file_type = SUFFIX_TO_FILE_TYPE.get(Path(original_filename).suffix.lower())
    if file_type is None:
        raise OperationError("unsupported_file_type")
    blob_hash = sha256_file(staged_path, on_chunk=checkpoint)
    dest = resolve_write_target(
        session,
        model=model,
        original_filename=original_filename,
        collection=None,
        target_library_id=None,
    )
    file_row = persist_artifact(
        session,
        ArtifactCommand(
            model=model,
            staged_path=staged_path,
            original_filename=original_filename,
            file_type=file_type,
            blob_hash=blob_hash,
            design=NewDesign(
                parent_ids=parent_ids,
                source_sha256=blob_hash,
                label=label.strip() if label and label.strip() else None,
                notes=notes.strip() if notes and notes.strip() else None,
                created_by=created_by,
            ),
            destination=dest,
            ingestion_key=ingestion_key,
            staged_origin=staged_origin,
        ),
    )
    assert file_row.id is not None
    return file_row
