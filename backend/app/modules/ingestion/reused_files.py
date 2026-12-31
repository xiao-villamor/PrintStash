"""Report bytes the library already holds without storing them again."""

from __future__ import annotations

from typing import TYPE_CHECKING

from sqlmodel import Session

from app.core.time import utcnow
from app.db.stored_ids import stored_id
from app.modules.ingestion.commit_outcome import CommitOutcome
from app.modules.ingestion.model_taxonomy import apply_taxonomy, resolved_once
from app.modules.storage.storage_ownership import finish_publication_batch

if TYPE_CHECKING:
    from app.modules.ingestion.batch_contracts import BatchCommitReference
    from app.modules.ingestion.ingestion import StagedArtifact
    from app.modules.ingestion.known_files import ReuseFile
    from app.modules.library.provenance import ProvenanceContext
    from app.modules.storage.storage_deletion import PreparedOwnedDeletion


def reuse_file(
    session: Session,
    artifact: StagedArtifact,
    placement: ReuseFile,
    *,
    provenance_context: ProvenanceContext | None,
    batch_commit: BatchCommitReference | None,
) -> CommitOutcome:
    """Report the File that already holds these bytes instead of adding one.

    Only a confirmed destination takes the upload's tags. It keeps its place in the
    library, unless the collection it was in is gone.
    """
    model, file = placement.model, placement.file
    if artifact.confirmation is not None:
        home = (
            resolved_once(session, artifact.collection)
            if placement.homeless and artifact.collection
            else None
        )
        apply_taxonomy(session, model, home, artifact.tags)
    retirements: tuple[PreparedOwnedDeletion, ...] = ()
    if provenance_context is not None:
        from app.modules.library.provenance import attach_existing_artifact

        retirements = attach_existing_artifact(
            session, file, provenance_context
        ).storage_retirements
    if batch_commit is not None:
        from .batch_store import record_committed

        record_committed(session, batch_commit, file, deduplicated=True)
    session.flush()
    finish_publication_batch(session, publications=(), retirements=retirements)
    session.commit()
    return CommitOutcome(
        model_id=stored_id(model),
        file_id=stored_id(file),
        created=False,
        deduplicated=True,
        committed_at=utcnow(),
    )
