"""Reads behind the Library grid: its cards, their previews and their revisions."""

from typing import Annotated

from fastapi import APIRouter, Depends, Query
from sqlmodel import Session

from app.core.security import require_user
from app.db.models import User
from app.db.session import get_session
from app.modules.library.model_views import browse, card_revisions
from app.schemas.library_browse import (
    BrowseCardRevisionQuery,
    BrowseCardRevisionsRead,
    BrowsePage,
    BrowseQuery,
    BrowseRevisionRead,
    BrowseThumbnailQuery,
    BrowseThumbnailsRead,
    CollectionPreviewQuery,
    CollectionPreviewRead,
)

router = APIRouter(prefix="/browse")


@router.get(
    "/revision",
    response_model=BrowseRevisionRead,
    summary="Check library catalog and authorization revisions",
)
def browse_revision(
    current_user: User = Depends(require_user),
    session: Session = Depends(get_session),
) -> BrowseRevisionRead:
    return browse.revision(session)


@router.get(
    "/thumbnails",
    response_model=BrowseThumbnailsRead,
    summary="Read bounded authorized thumbnail arrivals without rebuilding cards",
)
def browse_thumbnails(
    query: Annotated[BrowseThumbnailQuery, Query()],
    current_user: User = Depends(require_user),
    session: Session = Depends(get_session),
) -> BrowseThumbnailsRead:
    return browse.thumbnail_items(session, current_user, query.model_id)


@router.get(
    "/card-revisions",
    response_model=BrowseCardRevisionsRead,
    summary="Read the G-code revision each displayed card shows, with its print outcomes",
)
def browse_card_revisions(
    query: Annotated[BrowseCardRevisionQuery, Query()],
    current_user: User = Depends(require_user),
    session: Session = Depends(get_session),
) -> BrowseCardRevisionsRead:
    return card_revisions.card_revisions(session, current_user, query.model_id)


@router.get(
    "/collection-preview",
    response_model=CollectionPreviewRead,
    summary="Read four authorized collection cover references without card metadata",
)
def collection_preview(
    query: Annotated[CollectionPreviewQuery, Query()],
    current_user: User = Depends(require_user),
    session: Session = Depends(get_session),
) -> CollectionPreviewRead:
    return browse.collection_preview(session, current_user, query.collection)


@router.get(
    "", response_model=BrowsePage, summary="Revision-checked mixed library cards"
)
def browse_models(
    query: Annotated[BrowseQuery, Query()],
    current_user: User = Depends(require_user),
    session: Session = Depends(get_session),
) -> BrowsePage:
    return browse.page_items(session, current_user, query)
