"""SQL predicates for structured library filters."""

from __future__ import annotations

from collections.abc import Sequence

from sqlalchemy import ColumnElement, and_, func, or_
from sqlmodel import Session, col, select

from app.db.content_search import ranked_model_matches
from app.db.models import (
    SENTINEL_MODEL_HASH,
    Collection,
    File,
    FileRevisionStatus,
    FileType,
    Metadata,
    Model,
    ModelStar,
    Printer,
    PrinterFile,
    PrintJob,
    User,
)
from app.db.scopes import live
from app.modules.analytics.print_facts import TERMINAL_STATES, counts_as
from app.modules.derivatives.kinds import MESH_TYPES
from app.modules.library import library_search
from app.modules.printing.sent_files import is_print
from app.schemas.models import ModelFilters, RevisionStatusFilter

from .access import _apply_model_access

# ---------------------------------------------------------------------------
# Browse list
# ---------------------------------------------------------------------------


def _reads_artifact_rows(filters: ModelFilters) -> bool:
    return any(
        (
            filters.material_type,
            filters.slicer_name,
            filters.printer_model,
            filters.storage,
            filters.uploaded_after,
            filters.uploaded_before,
        )
    )


_MAX_STATUS_CANDIDATES = 64


def _has_status(wanted: Sequence[RevisionStatusFilter]) -> ColumnElement[bool]:
    marked = [
        FileRevisionStatus(status)
        for status in wanted
        if status is not RevisionStatusFilter.UNMARKED
    ]
    matches = col(File.revision_status).in_(marked)
    if RevisionStatusFilter.UNMARKED in wanted:
        return or_(matches, unmarked_revision())
    return matches


def unmarked_revision() -> ColumnElement[bool]:
    """A G-code file nobody gave a status; other files never have one."""
    return and_(
        col(File.file_type) == FileType.GCODE, col(File.revision_status).is_(None)
    )


def rare_status_model_ids(
    session: Session, filters: ModelFilters
) -> tuple[int, ...] | None:
    """Return matching Model IDs only when the status index yields a short list.

    Keep a row for each candidate, even a trashed or inactive one, so the
    limit counts all index hits before deciding whether the list is complete.
    Unmarked revisions are never few enough to look up first.
    """
    if RevisionStatusFilter.UNMARKED in filters.revision_status:
        return None
    candidates = (
        select(File.id)
        .where(_has_status(filters.revision_status))
        .limit(_MAX_STATUS_CANDIDATES + 1)
        .subquery()
    )
    matches = (
        select(Model.id)
        .select_from(candidates)
        .outerjoin(File, and_(col(File.id) == candidates.c.id, live(File)))
        .outerjoin(
            Model,
            and_(
                col(Model.id) == File.model_id,
                col(Model.active_design_version_id) == File.design_version_id,
            ),
        )
    )
    ids = session.exec(matches).all()
    if len(ids) > _MAX_STATUS_CANDIDATES:
        return None
    return tuple(model_id for model_id in ids if model_id is not None)


def _apply_structured_filters(
    stmt, filters: ModelFilters, *, status_model_ids: tuple[int, ...] | None
):
    if _reads_artifact_rows(filters):
        artifact_ids = select(File.model_id).where(live(File))
        metadata_filters = any(
            (filters.material_type, filters.slicer_name, filters.printer_model)
        )
        if metadata_filters:
            artifact_ids = artifact_ids.join(Metadata, col(Metadata.file_id) == File.id)
        if filters.file_type:
            artifact_ids = artifact_ids.where(
                col(File.file_type).in_(filters.file_type)
            )
        if len(set(filters.storage)) == 1:
            artifact_ids = artifact_ids.where(
                File.is_external == (filters.storage[0] == "external")
            )
        if filters.uploaded_after:
            artifact_ids = artifact_ids.where(
                File.uploaded_at >= filters.uploaded_after
            )
        if filters.uploaded_before:
            artifact_ids = artifact_ids.where(
                File.uploaded_at <= filters.uploaded_before
            )
        if filters.material_type:
            artifact_ids = artifact_ids.where(
                func.lower(Metadata.material_type).in_(
                    value.lower() for value in filters.material_type
                )
            )
        if filters.slicer_name:
            artifact_ids = artifact_ids.where(
                func.lower(Metadata.slicer_name).in_(
                    value.lower() for value in filters.slicer_name
                )
            )
        if filters.printer_model:
            artifact_ids = artifact_ids.where(
                func.lower(Metadata.printer_model).in_(
                    value.lower() for value in filters.printer_model
                )
            )
        stmt = stmt.where(col(Model.id).in_(artifact_ids))
    elif filters.file_type:
        of_type = select(File.id).where(
            File.model_id == Model.id,
            live(File),
            col(File.file_type).in_(filters.file_type),
        )
        stmt = stmt.where(of_type.correlate(Model).exists())

    if status_model_ids is not None:
        stmt = stmt.where(col(Model.id).in_(status_model_ids))
    elif filters.revision_status:
        stmt = stmt.where(
            select(File.id)
            .where(
                File.model_id == Model.id,
                col(File.design_version_id) == Model.active_design_version_id,
                _has_status(filters.revision_status),
                live(File),
            )
            .correlate(Model)
            .exists()
        )

    if filters.untagged:
        stmt = stmt.where(library_search.untagged())

    ranges = (
        (col(Metadata.bbox_x_mm), filters.extent_x),
        (col(Metadata.bbox_y_mm), filters.extent_y),
        (col(Metadata.bbox_z_mm), filters.extent_z),
    )
    if any(bounds is not None for _, bounds in ranges):
        measured = (
            select(File.id)
            .join(Metadata, col(Metadata.file_id) == File.id)
            .where(
                File.model_id == Model.id,
                live(File),
                col(Metadata.bbox_x_mm).is_not(None),
                col(Metadata.bbox_y_mm).is_not(None),
                col(Metadata.bbox_z_mm).is_not(None),
                col(File.file_type).in_(MESH_TYPES),
            )
            .order_by(col(File.version).desc())
            .correlate(Model)
            .limit(1)
            .scalar_subquery()
        )
        match = select(Metadata.file_id).where(Metadata.file_id == measured)
        for column, bounds in ranges:
            if bounds is not None:
                if bounds.min_mm is not None:
                    match = match.where(column >= bounds.min_mm)
                if bounds.max_mm is not None:
                    match = match.where(column <= bounds.max_mm)
        stmt = stmt.where(match.exists())

    printed_in_range = any(
        value is not None
        for value in (
            filters.printed_after,
            filters.printed_before,
            filters.print_duration_min_s,
            filters.print_duration_max_s,
        )
    )
    if filters.printed is False:
        # NOT EXISTS also handles captured jobs that have no attached Model.
        any_job = (
            select(PrintJob.id)
            .where(PrintJob.model_id == Model.id, live(PrintJob), is_print())
            .exists()
        )
        stmt = stmt.where(~any_job)
    if filters.print_outcome:
        stmt = stmt.where(
            col(Model.id).in_(
                select(PrintJob.model_id).where(*print_job_predicates(filters))
            )
        )
    elif filters.printed is True or printed_in_range:
        matching_job = (
            select(PrintJob.id)
            .where(PrintJob.model_id == Model.id, *print_job_predicates(filters))
            .exists()
        )
        stmt = stmt.where(matching_job)

    return stmt


def print_job_predicates(filters: ModelFilters):
    """Date, outcome and real duration describe the same live print."""
    counted = is_print()
    if waiting := set(filters.print_outcome).difference(TERMINAL_STATES):
        counted |= col(PrintJob.state).in_(waiting)
    predicates = [live(PrintJob), counted]
    if filters.print_outcome:
        predicates.append(counts_as(filters.print_outcome))
    if filters.printed_after is not None:
        predicates.append(col(PrintJob.finished_at) >= filters.printed_after)
    if filters.printed_before is not None:
        predicates.append(col(PrintJob.finished_at) < filters.printed_before)
    if filters.print_duration_min_s is not None:
        predicates.append(
            col(PrintJob.actual_duration_s) >= filters.print_duration_min_s
        )
    if filters.print_duration_max_s is not None:
        predicates.append(
            col(PrintJob.actual_duration_s) < filters.print_duration_max_s
        )
    return predicates


def names_its_models(filters: ModelFilters) -> bool:
    """Whether a filter lists the matching ids, so rows are looked up by them."""
    return bool(
        filters.favorites
        or filters.tag
        or filters.printer_id is not None
        or filters.printer_presence == "any"
        or _reads_artifact_rows(filters)
    )


def _not_the_sentinel(*, named: bool):
    """Exclude the placeholder Model without steering the read to a slower index.

    Testing the hash of a row looked up by id is free. It would keep any other
    view from being answered by an index, because no card index holds the hash.
    """
    if named:
        return Model.hash != SENTINEL_MODEL_HASH
    return col(Model.id).not_in(
        select(Model.id).where(Model.hash == SENTINEL_MODEL_HASH)
    )


def filtered_with_rank(
    session: Session,
    user: User,
    filters: ModelFilters,
    *,
    visible=None,
    status_model_ids: tuple[int, ...] | None = None,
):
    stmt = select(Model).where(
        live(Model),
        _not_the_sentinel(
            named=status_model_ids is not None or names_its_models(filters)
        ),
    )
    stmt = _apply_model_access(stmt, session, user, visible=visible)
    if filters.has_similar_candidates is not None:
        from .extensions import has_open_candidates

        predicate = has_open_candidates(session, user)
        stmt = stmt.where(predicate if filters.has_similar_candidates else ~predicate)
    if filters.favorites:
        stmt = stmt.where(
            col(Model.id).in_(
                select(ModelStar.model_id).where(ModelStar.user_id == user.id)
            )
        )
    if filters.direct:
        if filters.collection:
            cat_path = filters.collection.strip().strip("/").lower()
            stmt = stmt.where(
                col(Model.collection_id)
                == select(Collection.id)
                .where(Collection.path == cat_path)
                .scalar_subquery()
            )
        else:
            stmt = stmt.where(col(Model.collection_id).is_(None))
    elif filters.collection:
        cat_path = filters.collection.strip().strip("/").lower()
        matching = select(Collection.id).where(
            (Collection.path == cat_path) | (Collection.path.startswith(cat_path + "/"))
        )
        stmt = stmt.where(col(Model.collection_id).in_(matching))
    matches = (
        ranked_model_matches(
            session, filters.q, stmt.with_only_columns(col(Model.id)).correlate(None)
        )
        if filters.q and filters.q.strip()
        else None
    )
    stmt = library_search.apply_library_search(
        stmt,
        query=filters.q,
        tag_slugs=filters.tag,
        matches=matches,
    )
    stmt = _apply_structured_filters(stmt, filters, status_model_ids=status_model_ids)
    present_model_ids = (
        select(File.model_id)
        .join(PrinterFile, col(PrinterFile.file_id) == File.id)
        .join(Printer, col(Printer.id) == PrinterFile.printer_id)
        .where(
            File.file_type == FileType.GCODE,
            live(File),
            live(Printer),
            col(PrinterFile.missing_since).is_(None),
        )
    )
    if filters.printer_id is not None:
        stmt = stmt.where(
            col(Model.id).in_(
                present_model_ids.where(PrinterFile.printer_id == filters.printer_id)
            )
        )
    elif filters.printer_presence == "any":
        stmt = stmt.where(col(Model.id).in_(present_model_ids))
    elif filters.printer_presence == "none":
        stmt = stmt.where(col(Model.id).not_in(present_model_ids))
    rank = (
        select(matches.c.score)
        .where(matches.c.model_id == Model.id)
        .correlate(Model)
        .scalar_subquery()
        if matches is not None
        else None
    )
    return stmt, rank


def _filtered_stmt(
    session: Session, user: User, filters: ModelFilters, *, visible=None
):
    return filtered_with_rank(session, user, filters, visible=visible)[0]
