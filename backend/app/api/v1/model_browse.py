"""Reads behind the Library grid: its cards, their previews and their revisions."""

from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request
from sqlmodel import Session

from app.core.security import (
    McpPrinterOperation,
    allow_mcp_printer_operation,
    require_user,
)
from app.db.models import PrinterRole, User
from app.db.session import get_session
from app.modules.identity import printer_rbac
from app.modules.library.model_views import browse, card_revisions, printable
from app.modules.printing import spool_levels
from app.schemas.fleet import FleetSpoolLevels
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
from app.schemas.printable import PrintablePage, PrintableQuery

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


async def _loaded_spool_levels(
    current_user: User = Depends(require_user),
    session: Session = Depends(get_session),
) -> FleetSpoolLevels:
    printer_ids = printer_rbac.accessible_printer_ids(
        session, current_user, PrinterRole.PRINT
    )
    return await spool_levels.read_levels(session, printer_ids)


@router.get(
    "/printable",
    response_model=PrintablePage,
    summary="Models a free printer can start with the filament it has loaded",
)
@allow_mcp_printer_operation(McpPrinterOperation.READ)
def browse_printable(
    request: Request,
    query: Annotated[PrintableQuery, Query()],
    current_user: User = Depends(require_user),
    levels: FleetSpoolLevels = Depends(_loaded_spool_levels),
    session: Session = Depends(get_session),
) -> PrintablePage:
    return printable.page_items(
        session,
        current_user,
        query,
        levels,
        capabilities=request.app.state.printer_provider_registry.capabilities,
    )


@router.get(
    "", response_model=BrowsePage, summary="Revision-checked mixed library cards"
)
def browse_models(
    query: Annotated[BrowseQuery, Query()],
    current_user: User = Depends(require_user),
    session: Session = Depends(get_session),
) -> BrowsePage:
    return browse.page_items(session, current_user, query)
