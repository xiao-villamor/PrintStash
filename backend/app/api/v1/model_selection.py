"""The read behind "Select all matching items" in the Library."""

from typing import Annotated

from fastapi import APIRouter, Depends, Query
from sqlmodel import Session

from app.core.security import require_user
from app.db.models import User
from app.db.session import get_session
from app.modules.library.model_views import browse as models_browse
from app.schemas.library_browse import BrowseSelectionPage, BrowseSelectionQuery

router = APIRouter(prefix="/browse")


@router.get(
    "/selection",
    response_model=BrowseSelectionPage,
    summary="Batch-action facts of every item a library view lists",
)
def browse_selection(
    query: Annotated[BrowseSelectionQuery, Query()],
    current_user: User = Depends(require_user),
    session: Session = Depends(get_session),
) -> BrowseSelectionPage:
    return models_browse.selection_items(session, current_user, query)
