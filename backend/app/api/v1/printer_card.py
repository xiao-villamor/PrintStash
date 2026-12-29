"""Light, speed and memory card of a Bambu printer.

Every route closes its session before it asks the printer: a slow answer must
not hold a database connection meanwhile.
"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import StreamingResponse
from printstash_core.printers import ProviderError
from printstash_core.printers.bambu import BambuClient
from printstash_core.printers.bambu_storage import CardFolder
from sqlmodel import Session, col, select
from starlette.background import BackgroundTask

from app.core.http import get_or_404
from app.core.security import require_user
from app.db.models import Printer, PrinterFile, PrinterRole, User
from app.db.session import get_session
from app.modules.identity import printer_rbac
from app.modules.printing import card_files
from app.modules.printing.printer_provider import (
    PrinterProviderRegistry,
    get_provider_client,
)
from app.modules.printing.printer_refusals import failure_status
from app.modules.storage.delivery_contracts import content_disposition
from app.schemas.printer_card import CardFileRead, SetLight, SetSpeedProfile

router = APIRouter(prefix="/printers", tags=["printers"])

_CardName = Annotated[str, Query(min_length=1, max_length=255)]


def _bambu(
    request: Request, printer_id: int, user: User, session: Session, role: PrinterRole
) -> tuple[Printer, BambuClient]:
    printer_rbac.require_printer_role(session, user, printer_id, role)
    printer = get_or_404(session, Printer, printer_id, "printer_not_found")
    registry: PrinterProviderRegistry = request.app.state.printer_provider_registry
    client = get_provider_client(printer, registry=registry)
    if not isinstance(client, BambuClient):
        raise HTTPException(409, detail="operation_not_supported_for_provider")
    return printer, client


_CARD_STATUS = {"bambu_ftps_not_found": 404, "bambu_ftps_path_invalid": 422}


def _failure(exc: ProviderError) -> HTTPException:
    status = _CARD_STATUS.get(exc.action_code) or failure_status(exc.code)
    return HTTPException(status, detail=exc.action_code)


@router.post("/{printer_id}/light", summary="Turn the chamber light on or off")
async def set_light(
    printer_id: int,
    payload: SetLight,
    request: Request,
    current_user: User = Depends(require_user),
    session: Session = Depends(get_session),
) -> dict:
    _, client = _bambu(request, printer_id, current_user, session, PrinterRole.CONTROL)
    session.close()
    try:
        await client.set_light(payload.on)
    except ProviderError as exc:
        raise _failure(exc) from exc
    return {"ok": True}


@router.post(
    "/{printer_id}/speed-profile", summary="Set the speed of the current print"
)
async def set_speed_profile(
    printer_id: int,
    payload: SetSpeedProfile,
    request: Request,
    current_user: User = Depends(require_user),
    session: Session = Depends(get_session),
) -> dict:
    _, client = _bambu(request, printer_id, current_user, session, PrinterRole.CONTROL)
    session.close()
    try:
        await client.set_speed(payload.profile)
    except ProviderError as exc:
        raise _failure(exc) from exc
    return {"ok": True}


@router.get(
    "/{printer_id}/card/{folder}",
    summary="Read one folder of the printer's memory card",
)
async def list_card_folder(
    printer_id: int,
    folder: CardFolder,
    request: Request,
    current_user: User = Depends(require_user),
    session: Session = Depends(get_session),
    limit: int = Query(default=1000, ge=1, le=1000),
) -> list[CardFileRead]:
    printer, client = _bambu(
        request, printer_id, current_user, session, PrinterRole.ADMIN
    )
    access = card_files.CardAccess.of(printer)
    session.close()
    try:
        listed = await client.list_folder(folder)
    except ProviderError as exc:
        raise _failure(exc) from exc
    return [
        CardFileRead(
            name=file.name,
            size_bytes=file.size,
            delete_etag=access.deletion_etag(folder, file),
        )
        for file in listed[:limit]
    ]


@router.delete(
    "/{printer_id}/card/{folder}",
    status_code=204,
    summary="Delete one file from a folder of the memory card",
    openapi_extra={
        "parameters": [
            {
                "name": "If-Match",
                "in": "header",
                "description": "Exact delete_etag from the listing.",
                "required": True,
                "schema": {"type": "string"},
            }
        ]
    },
    responses={
        412: {"description": "The file has changed. Read the folder again."},
        428: {"description": "The If-Match header is required."},
    },
)
async def delete_card_file(
    printer_id: int,
    folder: CardFolder,
    name: _CardName,
    request: Request,
    current_user: User = Depends(require_user),
    session: Session = Depends(get_session),
) -> None:
    printer, client = _bambu(
        request, printer_id, current_user, session, PrinterRole.ADMIN
    )
    access = card_files.CardAccess.of(printer)
    session.close()
    try:
        await card_files.delete(
            client,
            access,
            folder,
            name,
            request.headers.get("If-Match"),
        )
    except ProviderError as exc:
        raise _failure(exc) from exc


async def _download(
    session: Session, client: BambuClient, folder: CardFolder | None, name: str
) -> StreamingResponse:
    session.close()
    try:
        opened = await client.open_file(folder, name)
    except ProviderError as exc:
        raise _failure(exc) from exc
    headers = {
        "Content-Disposition": content_disposition(name.rsplit("/", 1)[-1]),
        "Cache-Control": "private, no-store",
    }
    if opened.size is not None:
        headers["Content-Length"] = str(opened.size)
    return StreamingResponse(
        opened.chunks,
        media_type="application/octet-stream",
        headers=headers,
        background=BackgroundTask(opened.close),
    )


@router.get(
    "/{printer_id}/card/{folder}/content",
    summary="Download one file from a folder of the memory card",
    response_class=StreamingResponse,
)
async def download_card_file(
    printer_id: int,
    folder: CardFolder,
    name: _CardName,
    request: Request,
    current_user: User = Depends(require_user),
    session: Session = Depends(get_session),
) -> StreamingResponse:
    _, client = _bambu(request, printer_id, current_user, session, PrinterRole.ADMIN)
    return await _download(session, client, folder, name)


@router.get(
    "/{printer_id}/files/{printer_file_id}/content",
    summary="Download a print stored on a Bambu printer",
    response_class=StreamingResponse,
)
async def download_printer_file(
    printer_id: int,
    printer_file_id: int,
    request: Request,
    current_user: User = Depends(require_user),
    session: Session = Depends(get_session),
) -> StreamingResponse:
    _, client = _bambu(request, printer_id, current_user, session, PrinterRole.ADMIN)
    row = session.exec(
        select(PrinterFile).where(
            PrinterFile.id == printer_file_id,
            PrinterFile.printer_id == printer_id,
            col(PrinterFile.missing_since).is_(None),
        )
    ).first()
    if row is None:
        raise HTTPException(404, detail="printer_file_not_found")
    return await _download(session, client, None, row.remote_filename)
