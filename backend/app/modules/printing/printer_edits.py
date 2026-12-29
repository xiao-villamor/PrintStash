"""Atomic settings edits, isolated from live printer telemetry.

The caller owns commit/rollback. Legacy edits remain accepted, but advance the
same settings history; credentials stay in the printer row and never in tokens.
"""

from sqlalchemy import update
from sqlalchemy.orm.attributes import set_committed_value
from sqlmodel import Session, col, select

from app.core.conditional_edits import parse_if_match
from app.core.errors import ErrorKind, OperationError
from app.db.models import (
    LibraryRevision,
    Printer,
    PrinterDispatchLease,
    PrinterRole,
    User,
)
from app.db.scopes import live
from app.modules.identity import printer_rbac
from app.schemas.editing import EditingBase, EditPrecondition


def expected_base(
    printer_id: int, precondition: EditPrecondition
) -> EditingBase | None:
    return parse_if_match(f"printer-{printer_id}", precondition)


def claim(
    session: Session, actor: User, printer: Printer, precondition: EditPrecondition
) -> None:
    if printer.id is None:
        raise ValueError("printer_edit_requires_persisted_row")
    base = expected_base(printer.id, precondition)
    statement = update(Printer).where(col(Printer.id) == printer.id, live(Printer))
    if base is not None:
        statement = statement.where(
            col(Printer.edit_version) == base.edit_version,
            select(col(LibraryRevision.epoch))
            .where(col(LibraryRevision.id) == 1)
            .scalar_subquery()
            == base.edit_epoch,
        )
    with session.no_autoflush:
        claimed = session.execute(
            statement.values(edit_version=col(Printer.edit_version) + 1)
            .returning(col(Printer.edit_version))
            .execution_options(synchronize_session=False)
        ).scalar_one_or_none()
        if claimed is None:
            raise OperationError("edit_conflict", kind=ErrorKind.PRECONDITION_FAILED)
        authority = session.execute(
            select(
                col(User.is_active), col(User.is_superuser), col(User.auth_version)
            ).where(col(User.id) == actor.id)
        ).one_or_none()
        if (
            authority is None
            or not authority.is_active
            or authority.auth_version != actor.auth_version
        ):
            raise OperationError("printer_permission_denied", kind=ErrorKind.FORBIDDEN)
        set_committed_value(actor, "is_superuser", authority.is_superuser)
        session.refresh(printer)
        printer_rbac.require_printer_role(session, actor, printer.id, PrinterRole.ADMIN)


def require_no_open_start(session: Session, printer: Printer) -> None:
    """Refuse a new setup while a start is reserved, being sent or uncertain.

    The setup decides whether the answer to that start can mean a running print.
    Call it after ``claim``, whose row lock the start's own fence waits for.
    """
    if session.get(PrinterDispatchLease, printer.id, populate_existing=True):
        raise OperationError("printer_setup_start_open", kind=ErrorKind.CONFLICT)
