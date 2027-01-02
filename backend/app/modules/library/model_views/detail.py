"""Single-Model detail and version history queries."""

from __future__ import annotations

import json
from collections import Counter, defaultdict

from sqlalchemy import func
from sqlalchemy import select as sa_select
from sqlalchemy.orm import Session as SASession
from sqlmodel import Session, col, select

from app.core.errors import ErrorKind, OperationError
from app.db.models import (
    CollectionRole,
    DesignVersion,
    ExternalLibrary,
    File,
    FileType,
    Metadata,
    Model,
    ModelProvenanceField,
    ModelProvenanceSource,
    ModelSourceCover,
    ModelStar,
    PrintJob,
    PrintJobState,
    ProvenanceCapture,
    User,
)
from app.db.scopes import live, trashed
from app.db.stored_ids import stored_id
from app.modules.analytics.print_facts import print_outcome
from app.modules.derivatives import records as derivative_records
from app.modules.identity import rbac
from app.modules.library import collection_tree, provenance
from app.modules.printing.sent_files import is_print
from app.schemas.models import (
    ModelLibrarySourceRead,
    ModelRead,
    TrashedSourceFileRead,
)
from app.schemas.provenance import (
    ModelProvenanceRead,
    ModelSourceCoverRead,
    ProvenanceCaptureSummaryRead,
    ProvenanceFieldRead,
    ProvenanceSourceRead,
)

from .access import effective_model_role
from .extensions import similarity_summaries
from .previews import summaries as preview_summaries
from .projections import _file_reads_with_revisions, collection_name_for, thumb_url

# ---------------------------------------------------------------------------
# Detail
# ---------------------------------------------------------------------------


def provenance_detail(session: Session, model_id: int) -> ModelProvenanceRead:
    """Bind editable source fields and cover metadata to one Model version."""
    version_query = select(col(Model.edit_version), Model.edit_epoch).where(
        col(Model.id) == model_id
    )
    version = session.exec(version_query).one_or_none()
    if version is None:
        raise OperationError("model_not_found", kind=ErrorKind.NOT_FOUND)
    sources = _provenance_sources(session, model_id)
    # Scalar reads bypass an identity map populated before a concurrent writer.
    # Never attach a newer editing base to values composed from the older one.
    if session.exec(version_query).one_or_none() != version:
        raise OperationError("edit_snapshot_changed", kind=ErrorKind.CONFLICT)
    edit_version, edit_epoch = version
    return ModelProvenanceRead(
        edit_version=edit_version,
        edit_epoch=edit_epoch,
        sources=sources,
    )


def _provenance_sources(session: Session, model_id: int) -> list[ProvenanceSourceRead]:
    """Compose the safe provenance read model with fixed query count.

    Raw snapshots and actor identifiers deliberately stay inside persistence;
    this model-view exposes only values, origins, and capture summaries.
    """
    sources = list(
        session.exec(
            select(ModelProvenanceSource)
            .where(ModelProvenanceSource.model_id == model_id)
            .order_by(col(ModelProvenanceSource.id).asc())
        ).all()
    )
    source_ids = [stored_id(source) for source in sources]
    if not source_ids:
        return []
    fields_by_source: dict[int, list[ProvenanceFieldRead]] = defaultdict(list)
    for field in session.exec(
        select(ModelProvenanceField)
        .where(col(ModelProvenanceField.provenance_source_id).in_(source_ids))
        .order_by(col(ModelProvenanceField.field_name).asc())
    ).all():
        origin = field.captured_origin
        assert origin in ("confirmed", "inferred")
        fields_by_source[field.provenance_source_id].append(
            ProvenanceFieldRead(
                field_name=field.field_name,
                captured_value=json.loads(field.captured_value_json),
                captured_origin=origin,
                user_value=json.loads(field.user_value_json)
                if field.user_value_json is not None
                else None,
                user_override_set=field.user_override_set,
                effective_value=provenance.effective_value(field),
                effective_origin="user" if field.user_override_set else origin,
                captured_at=field.captured_at,
                user_updated_at=field.user_updated_at,
            )
        )
    captures_by_source: dict[int, list[ProvenanceCaptureSummaryRead]] = defaultdict(
        list
    )
    for capture in session.exec(
        select(ProvenanceCapture)
        .where(col(ProvenanceCapture.provenance_source_id).in_(source_ids))
        .order_by(
            col(ProvenanceCapture.captured_at).desc(), col(ProvenanceCapture.id).desc()
        )
    ).all():
        captures_by_source[capture.provenance_source_id].append(
            ProvenanceCaptureSummaryRead(
                id=stored_id(capture),
                snapshot_sha256=capture.snapshot_sha256,
                adapter_version=capture.adapter_version,
                source_revision=capture.source_revision,
                captured_at=capture.captured_at,
                checked_at=capture.checked_at,
            )
        )
    covers = {
        cover.provenance_source_id: ModelSourceCoverRead.model_validate(cover)
        for cover in session.exec(
            select(ModelSourceCover).where(
                col(ModelSourceCover.provenance_source_id).in_(source_ids),
                ModelSourceCover.position == 0,
            )
        ).all()
    }
    return [
        ProvenanceSourceRead(
            id=source_id,
            provider=source.provider,
            source_item_id=source.source_item_id,
            canonical_url=source.canonical_url,
            source_revision=source.source_revision,
            tags=json.loads(source.tags_json),
            first_captured_at=source.first_captured_at,
            last_checked_at=source.last_checked_at,
            fields=fields_by_source[source_id],
            captures=captures_by_source[source_id],
            cover=covers.get(source_id),
        )
        for source, source_id in zip(sources, source_ids, strict=True)
    ]


def detail(session: Session, model_id: int, user: User) -> ModelRead | None:
    """Full model detail with files + metadata. None when missing or trashed.

    The derivatives revision is read first. One that finishes during the read
    then makes the revision look old, and the reader asks again; read last, it
    would mark fields from before the change as current.
    """
    derivatives_revision = derivative_records.model_revision(session, model_id)
    m = session.get(Model, model_id)
    if m is None or m.deleted_at is not None:
        return None
    role = effective_model_role(session, user, m)
    if not rbac.role_allows(role, CollectionRole.VIEW):
        return None

    files_with_meta = session.exec(
        select(File, Metadata)
        .where(File.model_id == model_id)
        .where(live(File))
        .outerjoin(Metadata, col(Metadata.file_id) == File.id)
        .order_by(col(File.version).asc())
    ).all()
    assert isinstance(files_with_meta, list)
    trashed_sources = session.exec(
        select(File)
        .where(
            col(File.model_id) == model_id,
            trashed(File),
            col(File.file_type) != FileType.GCODE,
            col(File.is_external).is_(False),
        )
        .order_by(col(File.deleted_at).desc())
    ).all()
    starred = (
        session.exec(
            select(ModelStar.id).where(
                ModelStar.user_id == user.id, ModelStar.model_id == model_id
            )
        ).first()
        is not None
    )
    collection_path = collection_name_for(m)
    collection_label = collection_tree.collection_labels(
        session, user, [collection_path]
    ).get(collection_path)

    return ModelRead(
        previews=preview_summaries(session, [m])[model_id],
        has_custom_cover=m.cover_filename is not None,
        similarity=similarity_summaries(session, user, [model_id]).get(model_id, {}),
        edit_epoch=m.edit_epoch,
        edit_version=m.edit_version,
        id=stored_id(m),
        name=m.name,
        slug=m.slug,
        hash=m.hash,
        collection=collection_path,
        collection_id=m.collection_id,
        collection_label=collection_label,
        description=m.description,
        source_url=m.source_url,
        effective_role=role,
        # m.tags loads via selectin (see the Model relationship) — no extra query.
        tags=sorted(t.name for t in m.tags),
        thumbnail_url=thumb_url(m),
        created_at=m.created_at,
        updated_at=m.updated_at,
        files=_file_reads_with_revisions(session, files_with_meta, model_id),
        active_design_version_id=m.active_design_version_id,
        design_version_count=session.exec(
            select(func.count())
            .select_from(DesignVersion)
            .where(DesignVersion.model_id == model_id)
        ).one(),
        trashed_source_files=[
            TrashedSourceFileRead(id=file.id, original_filename=file.original_filename)
            for file in trashed_sources
            if file.id is not None
        ],
        library_source=_library_source(session, model_id),
        starred=starred,
        derivatives_revision=derivatives_revision,
    )


def _library_source(session: Session, model_id: int) -> ModelLibrarySourceRead | None:
    """The source a new revision of this Model follows, as ingestion resolves it.

    Ingestion keeps a Model's new files in the source of its first live indexed
    file when write-back is on there, and in the vault otherwise; with Library
    sources switched off everything goes to the vault and no source is named.
    """
    from app.db.setup_state import external_libraries_enabled

    if not external_libraries_enabled(session):
        return None
    row = session.exec(
        select(ExternalLibrary.name, ExternalLibrary.writeback_enabled)
        .join(File, col(File.external_library_id) == ExternalLibrary.id)
        .where(
            File.model_id == model_id,
            col(File.is_external).is_(True),
            live(File),
        )
        .order_by(col(File.id).asc())
        .limit(1)
    ).first()
    if row is None:
        return None
    name, writeback_enabled = row
    return ModelLibrarySourceRead(name=name, writeback_enabled=writeback_enabled)


def artifact_outcomes(
    session: SASession, model_id: int, file_ids: list[int]
) -> list[dict[str, object]]:
    """Aggregate measured print outcomes for selected live Artifacts."""
    ids = list(dict.fromkeys(file_ids))
    files = session.scalars(
        sa_select(col(File.id)).where(
            col(File.model_id) == model_id, col(File.id).in_(ids), live(File)
        )
    ).all()
    if len(files) != len(ids):
        return []
    jobs = session.execute(
        sa_select(
            col(PrintJob.file_id),
            print_outcome(),
            col(PrintJob.actual_duration_s),
            col(PrintJob.filament_g_effective),
            col(PrintJob.cost),
        ).where(
            col(PrintJob.model_id) == model_id,
            col(PrintJob.file_id).in_(ids),
            is_print(),
            live(PrintJob),
        )
    ).all()
    result: list[dict[str, object]] = []
    for file_id in ids:
        counts: Counter[PrintJobState | None] = Counter()
        durations: list[int] = []
        filament: list[float] = []
        costs: list[float] = []
        for artifact_id, state, seconds, grams, cost in jobs:
            if artifact_id != file_id:
                continue
            counts[state] += 1
            if seconds is not None:
                durations.append(seconds)
            if grams is not None:
                filament.append(grams)
            if cost is not None:
                costs.append(cost)
        completed = counts[PrintJobState.COMPLETED]
        failed = counts[PrintJobState.FAILED]
        decided = completed + failed
        result.append(
            {
                "file_id": file_id,
                "print_count": counts.total(),
                "completed_count": completed,
                "failed_count": failed,
                "cancelled_count": counts[PrintJobState.CANCELLED],
                "success_rate": completed / decided if decided else None,
                "average_duration_s": sum(durations) / len(durations)
                if durations
                else None,
                "total_filament_g": sum(filament) if filament else None,
                "total_cost": sum(costs) if costs else None,
            }
        )
    return result
