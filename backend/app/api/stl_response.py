"""Serve a persisted STL preview or report its durable preparation outcome."""

from pathlib import Path

from fastapi import HTTPException, Request, Response
from sqlmodel import Session

from app.api.derived_response import on_demand_response
from app.db.models import SENTINEL_FILE_HASH, DerivativeKind, File, JobKind
from app.modules.derivatives.kinds import VIEWER_TYPES
from app.modules.storage.artifact_delivery import DeliveryPurpose


def derived_stl_response(
    session: Session, file: File, request: Request, purpose: DeliveryPurpose
) -> Response:
    if file.file_type not in VIEWER_TYPES:
        raise HTTPException(status_code=404, detail="unsupported_format")
    if file.sha256 == SENTINEL_FILE_HASH:
        raise HTTPException(status_code=409, detail="file_hash_pending")
    return on_demand_response(
        session,
        file,
        request,
        purpose,
        kind=DerivativeKind.VIEWER_STL,
        demand=JobKind.DERIVATIVES_VIEWER_STL,
        filename=lambda _row: f"{Path(file.original_filename).stem}.stl",
        media_type="application/sla",
    )
