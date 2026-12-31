"""The revision line of each displayed card, read for a whole screen at once."""

from __future__ import annotations

from collections import defaultdict

from sqlalchemy import case, func, or_, select
from sqlmodel import Session, col

from app.core.errors import ErrorKind, OperationError
from app.db.models import (
    SENTINEL_MODEL_HASH,
    File,
    FileType,
    Model,
    Printer,
    PrintJob,
    User,
)
from app.db.scopes import live
from app.db.transactions import read_snapshot
from app.modules.identity import rbac
from app.modules.printing.sent_files import is_print
from app.schemas.library_browse import (
    BrowseCardRevision,
    BrowseCardRevisionsRead,
    CardPrintOutcome,
)

from .browse import confirm_access, revision


def card_revisions(
    session: Session, user: User, model_ids: list[int]
) -> BrowseCardRevisionsRead:
    """Each readable Model's recommended G-code, or its newest without one.

    Only the active Design Version's Revisions count, numbered within it.

    A Model that is trashed, unreadable or without G-code is left out, so the
    answer never tells those apart. Print history belongs to administrators;
    anyone else receives no outcomes.
    """
    ids = list(dict.fromkeys(model_ids))
    authenticated_version = user.auth_version
    with read_snapshot(session):
        authorization_revision = revision(session).authorization_revision
        session.refresh(user)
        if not user.is_active or user.auth_version != authenticated_version:
            raise OperationError(
                "collection_permission_denied", kind=ErrorKind.FORBIDDEN
            )
        shown = _shown_revisions(session, user, ids)
        outcomes = (
            _print_outcomes(session, {row.model_id: row.id for row in shown.values()})
            if user.is_superuser
            else None
        )
    confirm_access(session, authorization_revision)
    return BrowseCardRevisionsRead(
        items=[
            BrowseCardRevision(
                model_id=model_id,
                file_id=row.id,
                original_filename=row.original_filename,
                revision_number=row.number,
                revision_label=row.revision_label,
                revision_status=row.revision_status,
                is_recommended=row.is_recommended,
                outcomes=outcomes[row.id] if outcomes is not None else None,
            )
            for model_id in ids
            if (row := shown.get(model_id)) is not None
        ]
    )


def _readable_model_ids(user: User, ids: list[int]):
    requested = col(Model.id).in_(ids)
    folders = rbac.accessible_candidate_collection_ids_stmt(
        user, select(col(Model.collection_id)).where(requested)
    )
    in_folder = col(Model.collection_id).in_(folders)
    return select(col(Model.id)).where(
        requested,
        live(Model),
        col(Model.hash) != SENTINEL_MODEL_HASH,
        or_(in_folder, col(Model.collection_id).is_(None))
        if user.is_superuser
        else in_folder,
    )


def _shown_revisions(session: Session, user: User, ids: list[int]):
    of_model = col(File.model_id)
    ranked = (
        select(
            col(File.id),
            of_model,
            col(File.original_filename),
            col(File.revision_label),
            col(File.revision_status),
            col(File.is_recommended),
            func.row_number()
            .over(partition_by=of_model, order_by=col(File.version).asc())
            .label("number"),
            func.row_number()
            .over(
                partition_by=of_model,
                order_by=(col(File.is_recommended).desc(), col(File.version).desc()),
            )
            .label("position"),
        )
        .where(
            of_model.in_(_readable_model_ids(user, ids)),
            col(File.design_version_id).in_(
                select(col(Model.active_design_version_id)).where(
                    col(Model.id).in_(ids)
                )
            ),
            col(File.file_type) == FileType.GCODE,
            live(File),
        )
        .subquery()
    )
    return {
        row.model_id: row
        for row in session.execute(select(ranked).where(ranked.c.position == 1))
    }


def _print_outcomes(
    session: Session, files: dict[int, int]
) -> dict[int, list[CardPrintOutcome]]:
    outcomes: dict[int, list[CardPrintOutcome]] = defaultdict(list)
    if not files:
        return outcomes
    printer_name = case(
        (col(Printer.id).is_not(None), col(Printer.name)),
        else_=func.coalesce(
            func.nullif(col(PrintJob.printer_name), ""), "Unknown printer"
        ),
    ).label("printer_name")
    for file_id, state, name, count in session.execute(
        select(col(PrintJob.file_id), col(PrintJob.state), printer_name, func.count())
        .outerjoin(Printer, col(Printer.id) == col(PrintJob.printer_id))
        .where(
            col(PrintJob.model_id).in_(files),
            col(PrintJob.file_id).in_(files.values()),
            live(PrintJob),
            is_print(),
        )
        .group_by(col(PrintJob.file_id), col(PrintJob.state), printer_name)
        .order_by(func.max(col(PrintJob.created_at)).desc(), func.min(col(PrintJob.id)))
    ):
        outcomes[file_id].append(
            CardPrintOutcome(state=state, printer_name=name, count=count)
        )
    return outcomes
