"""Tell a slicer what is known about the parts on its plate."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass

from sqlalchemy import func, or_
from sqlmodel import Session, col, select

from app.db.models import (
    Collection,
    File,
    FileRevisionStatus,
    FileType,
    Metadata,
    Model,
    PrintJob,
    PrintJobState,
    RevisionProject,
    User,
)
from app.db.scopes import live
from app.db.stored_ids import stored_id
from app.modules.analytics.print_facts import print_outcome
from app.modules.library import collection_tree
from app.modules.printing.sent_files import is_print
from app.schemas.plate_history import (
    PlateHistoryRead,
    PlateModelRead,
    PlatePartMatched,
    PlatePartUnmatched,
    PlateRevisionRead,
    PrintCountsRead,
)

from .access import accessible_live_model_ids_stmt

SHOWN_REVISIONS = 5
_USEFULNESS = {
    FileRevisionStatus.KNOWN_GOOD: 0,
    None: 1,
    FileRevisionStatus.NEEDS_TEST: 2,
    FileRevisionStatus.FAILED: 3,
    FileRevisionStatus.ARCHIVED: 4,
}


@dataclass(frozen=True)
class _Origin:
    """The Model a part came from, and the Design Versions that hold its file."""

    model_id: int
    design_version_ids: frozenset[int]


def plate_history(
    session: Session, user: User, *, file_ids: list[int], names: list[str]
) -> PlateHistoryRead:
    """Answer for each part, with a fixed number of queries.

    Outcomes belong to administrators, as they do on Model cards.
    """
    by_id, by_name = _origins(session, user, set(file_ids), set(names))
    origins = {
        origin for found in (*by_id.values(), *by_name.values()) for origin in found
    }
    models = _models(session, user, {origin.model_id for origin in origins})
    parts: list[PlatePartMatched | PlatePartUnmatched] = []
    for file_id in dict.fromkeys(file_ids):
        parts.append(_part(by_id.get(file_id, ()), models, file_id=file_id))
    for name in dict.fromkeys(names):
        parts.append(_part(by_name.get(name, ()), models, name=name))
    return PlateHistoryRead(parts=parts)


def _origins(
    session: Session, user: User, file_ids: set[int], names: set[str]
) -> tuple[dict[int, list[_Origin]], dict[str, list[_Origin]]]:
    """Look the parts up by their own indexes, then check access to those Models.

    Asked in one step, the planner walks every accessible Model instead. A part has
    a Revision's id when it came from the project kept with that Revision.
    """
    wanted = (
        select(col(File.id))
        .where(col(File.id).in_(file_ids))
        .union(select(col(File.id)).where(col(File.original_filename).in_(names)))
    )
    candidates = select(col(File.model_id)).where(col(File.id).in_(wanted))
    rows = session.exec(
        select(
            File.id, File.original_filename, File.model_id, File.design_version_id
        ).where(
            col(File.id).in_(wanted),
            or_(
                col(File.id).in_(file_ids),
                col(File.file_type) != FileType.GCODE,
            ),
            col(File.model_id).in_(
                accessible_live_model_ids_stmt(session, user).where(
                    col(Model.id).in_(candidates)
                )
            ),
            live(File),
        )
    ).all()
    by_id: dict[int, list[_Origin]] = {}
    versions: dict[str, dict[int, set[int]]] = defaultdict(lambda: defaultdict(set))
    for file_id, name, model_id, version_id in rows:
        if file_id in file_ids:
            by_id[file_id] = [_Origin(model_id, frozenset({version_id}))]
        if name in names:
            versions[name][model_id].add(version_id)
    return by_id, {
        name: [
            _Origin(model_id, frozenset(version_ids))
            for model_id, version_ids in holders.items()
        ]
        for name, holders in versions.items()
    }


@dataclass(frozen=True)
class _History:
    name: str
    collection_label: str | None
    revisions: list[tuple[File, Metadata | None, int]]
    counts: dict[int, PrintCountsRead] | None
    projects: frozenset[int]


def _models(session: Session, user: User, ids: set[int]) -> dict[int, _History]:
    if not ids:
        return {}
    rows = session.exec(
        select(Model.id, Model.name, Collection.path)
        .outerjoin(Collection, col(Collection.id) == col(Model.collection_id))
        .where(col(Model.id).in_(ids))
    ).all()
    labels = collection_tree.collection_labels(session, user, (row[2] for row in rows))
    revisions = _revisions(session, ids)
    projects = frozenset(
        session.exec(
            select(RevisionProject.file_id)
            .join(File, col(File.id) == col(RevisionProject.file_id))
            .where(col(File.model_id).in_(ids))
        )
    )
    counts = _counts(session, ids) if user.is_superuser else None
    return {
        model_id: _History(
            name=name,
            collection_label=labels.get(path) if path is not None else None,
            revisions=revisions[model_id],
            counts=counts,
            projects=projects,
        )
        for model_id, name, path in rows
        if model_id is not None
    }


def _revisions(
    session: Session, model_ids: set[int]
) -> dict[int, list[tuple[File, Metadata | None, int]]]:
    """Every sliced Revision, numbered within its Design Version."""
    result: dict[int, list[tuple[File, Metadata | None, int]]] = defaultdict(list)
    numbers: dict[int, int] = defaultdict(int)
    for revision, metadata in session.exec(
        select(File, Metadata)
        .outerjoin(Metadata, col(Metadata.file_id) == col(File.id))
        .where(
            col(File.model_id).in_(model_ids),
            File.file_type == FileType.GCODE,
            live(File),
        )
        .order_by(col(File.version).asc())
    ):
        numbers[revision.design_version_id] += 1
        result[revision.model_id].append(
            (revision, metadata, numbers[revision.design_version_id])
        )
    return result


def _counts(session: Session, model_ids: set[int]) -> dict[int, PrintCountsRead]:
    outcome = print_outcome()
    states: dict[int, dict[PrintJobState, int]] = defaultdict(dict)
    for file_id, state, count in session.execute(
        select(col(PrintJob.file_id), outcome, func.count())
        .where(col(PrintJob.model_id).in_(model_ids), live(PrintJob), is_print())
        .group_by(col(PrintJob.file_id), outcome)
    ):
        states[file_id][state] = count
    return {
        file_id: PrintCountsRead(
            completed=ended.get(PrintJobState.COMPLETED, 0),
            failed=ended.get(PrintJobState.FAILED, 0),
            cancelled=ended.get(PrintJobState.CANCELLED, 0),
        )
        for file_id, ended in states.items()
    }


def _total(counts: Iterable[PrintCountsRead]) -> PrintCountsRead:
    total = PrintCountsRead()
    for count in counts:
        total.completed += count.completed
        total.failed += count.failed
        total.cancelled += count.cancelled
    return total


def _part(
    origins: Iterable[_Origin],
    models: dict[int, _History],
    *,
    file_id: int | None = None,
    name: str | None = None,
) -> PlatePartMatched | PlatePartUnmatched:
    found = list(origins)
    if len(found) != 1:
        return PlatePartUnmatched(
            match="ambiguous" if found else "not_found", file_id=file_id, name=name
        )
    [origin] = found
    return PlatePartMatched(
        file_id=file_id, name=name, model=_model(origin, models[origin.model_id])
    )


def _model(origin: _Origin, history: _History) -> PlateModelRead:
    counts = history.counts

    def prints(revision: File) -> PrintCountsRead | None:
        if counts is None:
            return None
        return counts.get(stored_id(revision), PrintCountsRead())

    def usefulness(entry: tuple[File, Metadata | None, int]) -> tuple[int, ...]:
        revision, _metadata, _number = entry
        ended = prints(revision)
        return (
            revision.design_version_id not in origin.design_version_ids,
            not revision.is_recommended,
            _USEFULNESS[revision.revision_status],
            -(ended.completed if ended is not None else 0),
            -revision.version,
        )

    ordered = sorted(history.revisions, key=usefulness)
    return PlateModelRead(
        id=origin.model_id,
        name=history.name,
        collection_label=history.collection_label,
        revision_count=len(ordered),
        prints=None
        if counts is None
        else _total(
            counts[stored_id(revision)]
            for revision, _, _ in ordered
            if stored_id(revision) in counts
        ),
        revisions=[
            _revision(
                entry,
                same_design=entry[0].design_version_id in origin.design_version_ids,
                prints=prints(entry[0]),
                has_project=stored_id(entry[0]) in history.projects,
            )
            for entry in ordered[:SHOWN_REVISIONS]
        ],
    )


def _revision(
    entry: tuple[File, Metadata | None, int],
    *,
    same_design: bool,
    prints: PrintCountsRead | None,
    has_project: bool,
) -> PlateRevisionRead:
    revision, stored, number = entry
    facts = stored or Metadata(file_id=stored_id(revision))
    return PlateRevisionRead(
        file_id=stored_id(revision),
        revision_number=number,
        revision_label=revision.revision_label,
        revision_status=revision.revision_status,
        revision_notes=revision.revision_notes,
        is_recommended=revision.is_recommended,
        same_design=same_design,
        uploaded_at=revision.uploaded_at,
        printer_model=facts.printer_model,
        nozzle_diameter_mm=facts.nozzle_diameter_mm,
        layer_height_mm=facts.layer_height_mm,
        infill_percent=facts.infill_percent,
        wall_loops=facts.wall_loops,
        support_material=facts.support_material,
        nozzle_temperature_c=facts.nozzle_temperature_c,
        bed_temperature_c=facts.bed_temperature_c,
        material_type=facts.material_type,
        material_brand=facts.material_brand,
        estimated_time_s=facts.estimated_time_s,
        filament_weight_g=facts.filament_weight_g,
        prints=prints,
        has_project=has_project,
    )
