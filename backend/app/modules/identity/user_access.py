"""What each person was given, read from the person's side."""

from __future__ import annotations

from sqlalchemy import and_, func
from sqlalchemy import select as sa_select
from sqlmodel import Session, col, select

from app.db.models import (
    Collection,
    CollectionPermission,
    Printer,
    PrinterCameraPermission,
    PrinterPermission,
    User,
)
from app.db.scopes import live
from app.schemas.auth import UserAccessCounts, UserAccessOverview, UserPrinterAccess


def overview(session: Session) -> UserAccessOverview:
    """Live grants per live account, in a fixed number of statements."""
    collections = dict(
        session.execute(
            sa_select(col(CollectionPermission.user_id), func.count())
            .join(Collection, col(Collection.id) == CollectionPermission.collection_id)
            .where(live(Collection))
            .group_by(col(CollectionPermission.user_id))
        ).all()
    )
    printers = dict(
        session.execute(
            sa_select(col(PrinterPermission.user_id), func.count())
            .join(Printer, col(Printer.id) == PrinterPermission.printer_id)
            .where(live(Printer))
            .group_by(col(PrinterPermission.user_id))
        ).all()
    )
    users = session.execute(
        sa_select(col(User.id)).where(live(User)).order_by(col(User.id))
    ).scalars()
    return UserAccessOverview(
        printer_count=session.exec(
            select(func.count()).select_from(Printer).where(live(Printer))
        ).one(),
        users=[
            UserAccessCounts(
                user_id=user_id,
                collections=collections.get(user_id, 0),
                printers=printers.get(user_id, 0),
            )
            for user_id in users
        ],
    )


def printers(session: Session, user_id: int) -> list[UserPrinterAccess]:
    """Every live printer with the role this person holds on it, if any."""
    rows = session.execute(
        sa_select(
            col(Printer.id),
            col(Printer.name),
            col(Printer.group),
            col(PrinterPermission.role),
            col(PrinterCameraPermission.role),
        )
        .outerjoin(
            PrinterPermission,
            and_(
                col(PrinterPermission.printer_id) == Printer.id,
                col(PrinterPermission.user_id) == user_id,
            ),
        )
        .outerjoin(
            PrinterCameraPermission,
            and_(
                col(PrinterCameraPermission.printer_id) == Printer.id,
                col(PrinterCameraPermission.user_id) == user_id,
            ),
        )
        .where(live(Printer))
        .order_by(func.lower(Printer.name), col(Printer.id))
    ).all()
    return [
        UserPrinterAccess(
            printer_id=printer_id,
            name=name,
            group=group,
            role=role,
            camera_role=camera_role,
        )
        for printer_id, name, group, role, camera_role in rows
    ]
