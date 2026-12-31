"""Each user's own Statistics dashboards."""

from fastapi import APIRouter, Depends, HTTPException, Response, status
from sqlmodel import Session

from app.core.security import allow_mcp_dashboards, require_auth, require_user
from app.db.models import User
from app.db.session import get_session
from app.modules.analytics import dashboard_files, dashboards
from app.modules.analytics.dashboard_files import (
    DashboardFile,
    DashboardImport,
    DashboardImportPreview,
)
from app.modules.analytics.dashboards import (
    DashboardCreate,
    DashboardRead,
    DashboardUpdate,
    OverviewRead,
    OverviewUpdate,
)

router = APIRouter(prefix="/analytics/dashboards", tags=["analytics"])

_NAME_TAKEN = "dashboard_name_exists"
_NOT_FOUND = "dashboard_not_found"
_CHANGED = "dashboard_changed"
_NOT_CHOSEN = "dashboard_subject_not_chosen"
_UNAVAILABLE = "dashboard_subject_unavailable"


def _user_id(user: User) -> int:
    assert user.id is not None
    return user.id


@router.get("", summary="List the current user's dashboards")
@allow_mcp_dashboards
def list_dashboards(
    current_user: User = Depends(require_user),
    session: Session = Depends(get_session),
) -> list[DashboardRead]:
    return dashboards.list_dashboards(session, _user_id(current_user))


# Declared before `/{dashboard_id}`, which would otherwise claim the path.
@router.get("/overview", summary="Read the current user's Statistics overview")
def read_overview(
    current_user: User = Depends(require_user),
    session: Session = Depends(get_session),
) -> OverviewRead:
    return dashboards.read_overview(session, _user_id(current_user))


@router.put(
    "/overview",
    dependencies=[Depends(require_auth)],
    summary="Replace the panels of the current user's overview",
)
def save_overview(
    payload: OverviewUpdate,
    current_user: User = Depends(require_user),
    session: Session = Depends(get_session),
) -> OverviewRead:
    return dashboards.save_overview(session, _user_id(current_user), payload)


@router.delete(
    "/overview",
    dependencies=[Depends(require_auth)],
    summary="Return the current user's overview to the default panels",
)
def reset_overview(
    current_user: User = Depends(require_user),
    session: Session = Depends(get_session),
) -> OverviewRead:
    return dashboards.reset_overview(session, _user_id(current_user))


@router.get(
    "/overview/export", summary="Export the current user's overview as a dashboard file"
)
def export_overview(
    current_user: User = Depends(require_user),
    session: Session = Depends(get_session),
) -> DashboardFile:
    return dashboard_files.export_overview(session, current_user)


@router.post(
    "/import/preview",
    dependencies=[Depends(require_auth)],
    summary="Match a dashboard file's printers and collections to this library",
)
def preview_import(
    payload: DashboardFile,
    current_user: User = Depends(require_user),
    session: Session = Depends(get_session),
) -> DashboardImportPreview:
    return dashboard_files.preview_import(session, current_user, payload)


@router.post(
    "/import",
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_auth)],
    summary="Create a dashboard from a dashboard file",
)
def import_dashboard(
    payload: DashboardImport,
    current_user: User = Depends(require_user),
    session: Session = Depends(get_session),
) -> DashboardRead:
    try:
        return dashboard_files.import_dashboard(session, current_user, payload)
    except dashboards.DashboardNameTaken:
        raise HTTPException(status_code=409, detail=_NAME_TAKEN) from None
    except dashboard_files.SubjectNotChosen:
        raise HTTPException(status_code=422, detail=_NOT_CHOSEN) from None
    except dashboard_files.SubjectUnavailable:
        raise HTTPException(status_code=422, detail=_UNAVAILABLE) from None
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from None


@router.get("/{dashboard_id}/export", summary="Export a dashboard as a file")
def export_dashboard(
    dashboard_id: int,
    current_user: User = Depends(require_user),
    session: Session = Depends(get_session),
) -> DashboardFile:
    file = dashboard_files.export_dashboard(session, current_user, dashboard_id)
    if file is None:
        raise HTTPException(status_code=404, detail=_NOT_FOUND)
    return file


@router.post(
    "",
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_auth)],
    summary="Create a dashboard",
)
@allow_mcp_dashboards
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
@allow_mcp_dashboards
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
    except dashboards.DashboardChanged:
        raise HTTPException(status_code=409, detail=_CHANGED) from None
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
