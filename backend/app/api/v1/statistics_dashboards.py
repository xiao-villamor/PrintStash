"""Each user's own Statistics dashboards."""

from fastapi import APIRouter, Depends, HTTPException, Response, status
from sqlmodel import Session

from app.core.security import require_auth, require_user
from app.db.models import User
from app.db.session import get_session
from app.modules.analytics import dashboards
from app.modules.analytics.dashboards import (
    DashboardCreate,
    DashboardRead,
    DashboardUpdate,
)

router = APIRouter(prefix="/analytics/dashboards", tags=["analytics"])

_NAME_TAKEN = "dashboard_name_exists"
_NOT_FOUND = "dashboard_not_found"


def _user_id(user: User) -> int:
    assert user.id is not None
    return user.id


@router.get("", summary="List the current user's dashboards")
def list_dashboards(
    current_user: User = Depends(require_user),
    session: Session = Depends(get_session),
) -> list[DashboardRead]:
    return dashboards.list_dashboards(session, _user_id(current_user))


@router.post(
    "",
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_auth)],
    summary="Create a dashboard",
)
def create_dashboard(
    payload: DashboardCreate,
    current_user: User = Depends(require_user),
    session: Session = Depends(get_session),
) -> DashboardRead:
    try:
        return dashboards.create_dashboard(session, _user_id(current_user), payload)
    except dashboards.DashboardNameTaken:
        raise HTTPException(status_code=409, detail=_NAME_TAKEN) from None
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from None


@router.patch(
    "/{dashboard_id}",
    dependencies=[Depends(require_auth)],
    summary="Rename a dashboard or replace its panels",
)
def update_dashboard(
    dashboard_id: int,
    payload: DashboardUpdate,
    current_user: User = Depends(require_user),
    session: Session = Depends(get_session),
) -> DashboardRead:
    try:
        result = dashboards.update_dashboard(
            session, _user_id(current_user), dashboard_id, payload
        )
    except dashboards.DashboardNameTaken:
        raise HTTPException(status_code=409, detail=_NAME_TAKEN) from None
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from None
    if result is None:
        raise HTTPException(status_code=404, detail=_NOT_FOUND)
    return result


@router.delete(
    "/{dashboard_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[Depends(require_auth)],
    summary="Delete a dashboard",
)
def delete_dashboard(
    dashboard_id: int,
    current_user: User = Depends(require_user),
    session: Session = Depends(get_session),
) -> Response:
    if not dashboards.delete_dashboard(session, _user_id(current_user), dashboard_id):
        raise HTTPException(status_code=404, detail=_NOT_FOUND)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
