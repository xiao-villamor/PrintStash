"""Administration-only costing summary and bounded portable export."""

from typing import Annotated

from fastapi import APIRouter, Depends, Query, Response
from sqlmodel import Session

from app.core.security import require_superuser
from app.db.models import User
from app.db.session import get_session
from app.modules.printing.expenses.reporting.export import bundle
from app.modules.printing.expenses.reporting.read import read
from app.schemas.cost_reports import CostReport, CostReportQuery

router = APIRouter(prefix="/cost-reports", tags=["Cost reports"])
Admin = Annotated[User, Depends(require_superuser)]
Database = Annotated[Session, Depends(get_session)]
Scope = Annotated[CostReportQuery, Query()]

_PRIVATE = {"Cache-Control": "private, no-store"}


@router.get("")
def cost_report(
    actor: Admin, session: Database, scope: Scope, response: Response
) -> CostReport:
    response.headers.update(_PRIVATE)
    return read(session, actor, scope).report


@router.get(
    "/export",
    response_class=Response,
    responses={
        200: {
            "content": {
                "application/zip": {"schema": {"type": "string", "format": "binary"}}
            }
        }
    },
)
def export_cost_report(actor: Admin, session: Database, scope: Scope) -> Response:
    content = bundle(read(session, actor, scope, export=True))
    return Response(
        content,
        media_type="application/zip",
        headers={
            **_PRIVATE,
            "Content-Disposition": 'attachment; filename="cost-report.zip"',
            "X-Content-Type-Options": "nosniff",
        },
    )
