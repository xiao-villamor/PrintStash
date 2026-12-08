"""Serve an Artifact's canonical 3MF package, preparing it on first request."""

from pathlib import Path

from fastapi import HTTPException, Request, Response
from sqlmodel import Session

from app.api.derived_response import on_demand_response
from app.db.models import SENTINEL_FILE_HASH, DerivativeKind, File, JobKind
from app.modules.derivatives.kinds import CANONICAL_3MF_TYPES
from app.modules.media import canonical_3mf
from app.modules.storage.artifact_delivery import DeliveryPurpose


def canonical_3mf_response(
    session: Session, file: File, request: Request, purpose: DeliveryPurpose
) -> Response:
    if file.file_type not in CANONICAL_3MF_TYPES:
        raise HTTPException(status_code=404, detail="unsupported_format")
    if not canonical_3mf.available():
        # The image always ships the writer; a source checkout may not.
        raise HTTPException(status_code=501, detail="canonical_3mf_unavailable")
    if file.sha256 == SENTINEL_FILE_HASH:
        raise HTTPException(status_code=409, detail="file_hash_pending")
    return on_demand_response(
        session,
        file,
        request,
        purpose,
        kind=DerivativeKind.CANONICAL_3MF,
        demand=JobKind.DERIVATIVES_CANONICAL_3MF,
        filename=lambda _row: f"{Path(file.original_filename).stem}.3mf",
        media_type=canonical_3mf.MEDIA_TYPE,
    )
