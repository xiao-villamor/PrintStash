"""Optional Similar Models adapter for the shared vector platform.

Only this consumer knows SimilarityRun writers, geometry Artifact identities and
EDIT-only candidate permissions. The store has no dependency on these owners.
"""

from typing import Iterable

from printstash_core.inference import EmbeddingSpace as SpaceContract
from printstash_core.inference.units import unit_component as unit_component
from printstash_core.inference.units import unit_key as unit_key
from printstash_core.inference.vectors import NeighborResult
from sqlalchemy import literal
from sqlalchemy import select as sa_select
from sqlmodel import Session, col, select

from app.db.models import File, Model, PassageVector, SimilarityRun, User
from app.modules.search import vector_store
from app.modules.search.vector_store import active_generation as active_generation
from app.modules.search.vector_store import has_unit as has_unit
from app.modules.search.vector_store import initialize as initialize
from app.modules.similarity.fingerprints import live_source_predicates
from app.modules.similarity.retrieval import editable_models


def publish(
    session: Session,
    actor: User,
    *,
    generation_id: int,
    space: SpaceContract,
    file_id: int,
    component_index: int,
    input_hash: str,
    vector: Iterable[float],
    run_id: int,
    writer: str,
) -> bool:
    """Publish one vector, fenced on the run's current execution (its writer).

    A superseded attempt of the run's Job no longer matches ``writer`` and
    publishes nothing.
    """
    owner = (
        select(SimilarityRun.id)
        .where(
            SimilarityRun.id == run_id,
            SimilarityRun.writer == writer,
            col(SimilarityRun.cancel_requested).is_(False),
            SimilarityRun.state == "running",
        )
        .exists()
    )
    source = (
        sa_select(
            literal("model").label("subject_type"),
            col(File.model_id).label("subject_id"),
            col(File.model_id),
            col(File.id).label("file_id"),
            literal(None).label("passage_id"),
        )
        .select_from(File)
        .join(Model, col(Model.id) == File.model_id)
        .where(
            col(File.id) == file_id,
            col(File.sha256) == input_hash,
            *live_source_predicates(),
            editable_models(session, actor),
            owner,
        )
    )
    changed = vector_store.publish(
        session,
        generation_id=generation_id,
        space=space,
        unit_kind="mesh_component" if component_index else "mesh_artifact",
        unit_key=unit_key(file_id, component_index, input_hash, space.render_recipe),
        input_hash=input_hash,
        vector=vector,
        source=source,
        states=("active",),
    )
    session.commit()
    return changed


def editable_vectors(session: Session, actor: User):
    """Match both seed and neighbor vectors to the Artifact's current Model."""
    return (
        select(PassageVector)
        .join(File, col(File.id) == PassageVector.file_id)
        .join(Model, col(Model.id) == PassageVector.model_id)
        .where(
            PassageVector.subject_type == "model",
            PassageVector.subject_id == Model.id,
            PassageVector.input_hash == File.sha256,
            File.model_id == Model.id,
            *live_source_predicates(),
            editable_models(session, actor),
        )
    )


def query(
    session: Session,
    actor: User,
    *,
    generation_id: int,
    space: SpaceContract,
    vector: Iterable[float],
    limit: int = 20,
    max_scan: int = 100_000,
    exclude_model_id: int | None = None,
) -> NeighborResult:
    allowed = editable_vectors(session, actor).with_only_columns(col(PassageVector.id))
    if exclude_model_id is not None:
        allowed = allowed.where(Model.id != exclude_model_id)
    return vector_store.query(
        session,
        generation_id=generation_id,
        space=space,
        vector=vector,
        allowed_ids=allowed,
        limit=limit,
        max_scan=max_scan,
    )
