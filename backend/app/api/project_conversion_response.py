"""Serve an OrcaSlicer or Bambu Studio project converted for the other slicer.

The download converts on first request, like a compact 3MF. "Open in slicer"
asks for a slicer by name: when the project was saved by the other one, the
slicer receives the converted project through a token URL, and otherwise the
original, as before.
"""

from __future__ import annotations

import json
from urllib.parse import quote

from fastapi import HTTPException, Request, Response
from fastapi.responses import JSONResponse
from sqlmodel import Session

from app.api.derived_response import (
    on_demand_response,
    prepared_output,
    stored_output,
    stored_response,
)
from app.db.models import (
    SENTINEL_FILE_HASH,
    ArtifactDerivative,
    DerivativeKind,
    File,
    FileType,
    JobKind,
)
from app.modules.derivatives import project_profiles
from app.modules.identity import auth
from app.modules.media import project_conversion
from app.modules.media.three_mf_profile import ProjectSlicer
from app.modules.storage.artifact_delivery import DeliveryPurpose
from app.schemas.jobs import DerivativeStatus
from app.schemas.slicer_links import SlicerLinkRead


def _filename(file: File, row: ArtifactDerivative) -> str:
    target = ProjectSlicer(json.loads(row.output_json)["target"])
    return project_conversion.converted_filename(file.original_filename, target)


def _require_convertible(file: File) -> None:
    if file.file_type != FileType.THREE_MF:
        raise HTTPException(status_code=404, detail="unsupported_format")
    if not project_conversion.available():
        # The image always ships the converter; a source checkout may not.
        raise HTTPException(status_code=501, detail="project_conversion_unavailable")
    if file.sha256 == SENTINEL_FILE_HASH:
        raise HTTPException(status_code=409, detail="file_hash_pending")


def project_conversion_response(
    session: Session, file: File, request: Request, purpose: DeliveryPurpose
) -> Response:
    _require_convertible(file)
    return on_demand_response(
        session,
        file,
        request,
        purpose,
        kind=DerivativeKind.PROJECT_CONVERSION,
        demand=JobKind.DERIVATIVES_PROJECT_CONVERSION,
        filename=lambda row: _filename(file, row),
        media_type=project_conversion.MEDIA_TYPE,
    )


def _saved_by(session: Session, file: File) -> ProjectSlicer | None:
    """The slicer the project's settings evidence names, once it is read."""
    read = project_profiles.read(session, file)
    if read.state is not DerivativeStatus.READY or read.profile is None:
        return None
    return read.profile.slicer


def slicer_url(
    session: Session, file: File, slicer: ProjectSlicer | None
) -> SlicerLinkRead | JSONResponse:
    """The URL ``slicer`` opens ``file`` from, converting a foreign project.

    A project is converted only when its settings evidence says the other
    slicer saved it; until that evidence is read, and for any other file or
    slicer, the original opens. While the conversion is prepared the answer is
    202, and a refused conversion is 422 with its reason.
    """
    assert file.id is not None
    token = auth.create_file_download_token(file.id)
    original = SlicerLinkRead(
        url=f"/api/v1/files/{file.id}/slicer/{token}/"
        f"{quote(file.original_filename, safe='')}",
        converted_for=None,
    )
    if slicer is None or file.file_type != FileType.THREE_MF:
        return original
    saved_by = _saved_by(session, file)
    if saved_by is None or project_conversion.TARGETS[saved_by] is not slicer:
        return original
    _require_convertible(file)
    outcome = prepared_output(
        session,
        file,
        kind=DerivativeKind.PROJECT_CONVERSION,
        demand=JobKind.DERIVATIVES_PROJECT_CONVERSION,
    )
    if isinstance(outcome, JSONResponse):
        return outcome
    name = quote(_filename(file, outcome), safe="")
    return SlicerLinkRead(
        url=f"/api/v1/files/{file.id}/slicer/{token}/project-conversion/{name}",
        converted_for=slicer,
    )


def slicer_conversion_response(
    session: Session, file: File, request: Request
) -> Response:
    """The converted project for a slicer's token URL, once it is ready.

    A slicer cannot wait for preparation: ``slicer_url`` only hands out this
    URL for a ready conversion.
    """
    row = stored_output(session, file, DerivativeKind.PROJECT_CONVERSION)
    if row is None:
        raise HTTPException(status_code=404, detail="project_conversion_not_ready")
    return stored_response(
        row,
        request,
        DeliveryPurpose.SLICER,
        filename=_filename(file, row),
        media_type=project_conversion.MEDIA_TYPE,
    )
