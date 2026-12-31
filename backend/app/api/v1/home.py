"""Each account's own Home layout."""

from fastapi import APIRouter, Depends, HTTPException, Response, status
from sqlmodel import Session

from app.core.security import allow_mcp_dashboards, require_auth, require_user
from app.db.models import User
from app.db.session import get_session
from app.modules.workshop_home import layout
from app.modules.workshop_home.layout import (
    HomeLayoutFile,
    HomeLayoutPreview,
    HomeLayoutRead,
    HomeLayoutUpdate,
)

router = APIRouter(prefix="/home", tags=["home"])


@router.get("/layout", summary="Read the current account's Home layout")
@allow_mcp_dashboards
def read_layout(
    response: Response,
    current_user: User = Depends(require_user),
    session: Session = Depends(get_session),
) -> HomeLayoutRead:
    response.headers["Cache-Control"] = "no-store"
    return layout.read_layout(session, current_user)


@router.get(
    "/layout/export", summary="Export the current account's Home layout as a file"
)
def export_layout(
    current_user: User = Depends(require_user),
    session: Session = Depends(get_session),
) -> HomeLayoutFile:
    return layout.export_layout(session, current_user)


@router.post(
    "/layout/preview",
    dependencies=[Depends(require_auth)],
    summary="Check a Home layout file for the current account without saving it",
)
@allow_mcp_dashboards
def preview_layout(
    payload: HomeLayoutFile,
    current_user: User = Depends(require_user),
) -> HomeLayoutPreview:
    return layout.preview_layout(current_user, payload)


@router.put(
    "/layout",
    dependencies=[Depends(require_auth)],
    summary="Replace the current account's Home layout",
)
def save_layout(
    payload: HomeLayoutUpdate,
    current_user: User = Depends(require_user),
    session: Session = Depends(get_session),
) -> HomeLayoutRead:
    try:
        return layout.save_layout(session, current_user, payload)
    except layout.WidgetNotAvailable:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail="home_widget_unavailable"
        ) from None


@router.delete(
    "/layout",
    dependencies=[Depends(require_auth)],
    summary="Return the current account's Home to the default layout",
)
def reset_layout(
    current_user: User = Depends(require_user),
    session: Session = Depends(get_session),
) -> HomeLayoutRead:
    return layout.reset_layout(session, current_user)
