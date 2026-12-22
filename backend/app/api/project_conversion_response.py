"""Serve an OrcaSlicer or Bambu Studio project converted for the other slicer.

The download converts on first request, like a compact 3MF. "Open in slicer"
asks for a slicer by name: when the project was saved by the other one, the
slicer receives the converted project through a token URL, and otherwise the
original, as before.
"""

from __future__ import annotations

from urllib.parse import quote

from fastapi import HTTPException, Request, Response
from fastapi.responses import JSONResponse
from sqlmodel import Session

from app.api.derived_response import (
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
from app.modules.media.three_mf_profile import ProfileFailure, ProjectSlicer
from app.modules.storage.artifact_delivery import DeliveryPurpose
from app.schemas.jobs import DerivativeStatus
from app.schemas.project_conversion import ConversionReview
from app.schemas.slicer_links import SlicerLinkRead


def _review(row: ArtifactDerivative) -> ConversionReview:
    return ConversionReview.model_validate_json(row.output_json)


def _require_acknowledgement(
    review: ConversionReview, acknowledged_report: str | None
) -> None:
    if (review.requires_acknowledgement() or acknowledged_report is not None) and (
        acknowledged_report != review.digest
    ):
        raise HTTPException(
            status_code=409, detail="conversion_acknowledgement_required"
        )


def _require_convertible(file: File) -> None:
    if file.file_type != FileType.THREE_MF:
        raise HTTPException(status_code=404, detail="unsupported_format")
    if not project_conversion.available():
        # The image always ships the converter; a source checkout may not.
        raise HTTPException(status_code=501, detail="project_conversion_unavailable")
    if file.sha256 == SENTINEL_FILE_HASH:
        raise HTTPException(status_code=409, detail="file_hash_pending")


def _prepare(session: Session, file: File) -> ArtifactDerivative | JSONResponse:
    _require_convertible(file)
    return prepared_output(
        session,
        file,
        kind=DerivativeKind.PROJECT_CONVERSION,
        demand=JobKind.DERIVATIVES_PROJECT_CONVERSION,
    )


def project_conversion_response(
    session: Session,
    file: File,
    request: Request,
    *,
    report: bool,
    acknowledged_report: str | None,
) -> Response:
    outcome = _prepare(session, file)
    if isinstance(outcome, JSONResponse):
        return outcome
    review = _review(outcome)
    if report:
        return JSONResponse(
            content=review.model_dump(mode="json", exclude_unset=True),
            headers={"Cache-Control": "private, no-store"},
        )
    _require_acknowledgement(review, acknowledged_report)
    return stored_response(
        outcome,
        request,
        DeliveryPurpose.DOWNLOAD,
        filename=project_conversion.converted_filename(
            file.original_filename, review.target
        ),
        media_type=project_conversion.MEDIA_TYPE,
    )


def slicer_url(
    session: Session,
    file: File,
    slicer: ProjectSlicer | None,
    acknowledged_report: str | None,
) -> SlicerLinkRead | ConversionReview | JSONResponse:
    """Offer the original, a conversion review, or a report-bound handoff."""
    assert file.id is not None
    if slicer is not None and file.file_type == FileType.THREE_MF:
        read = project_profiles.read(session, file)
        if read.failure_reason == ProfileFailure.SLICER_IDENTITY_AMBIGUOUS:
            raise HTTPException(status_code=422, detail=read.failure_reason)
        if read.state in {DerivativeStatus.QUEUED, DerivativeStatus.RUNNING}:
            return JSONResponse(
                status_code=202,
                content=read.model_dump(mode="json"),
                headers={"Cache-Control": "private, no-store", "Retry-After": "1"},
            )
        saved_by = read.profile.slicer if read.profile is not None else None
        if saved_by is not None and project_conversion.TARGETS[saved_by] == slicer:
            outcome = _prepare(session, file)
            if isinstance(outcome, JSONResponse):
                return outcome
            review = _review(outcome)
            if acknowledged_report is None:
                return JSONResponse(
                    content=review.model_dump(mode="json", exclude_unset=True),
                    headers={"Cache-Control": "private, no-store"},
                )
            _require_acknowledgement(review, acknowledged_report)
            token = auth.create_file_download_token(
                session, file.id, report_digest=review.digest
            )
            name = project_conversion.converted_filename(file.original_filename, slicer)
            return SlicerLinkRead(
                url=f"/api/v1/files/{file.id}/slicer/{token}/project-conversion/"
                f"{quote(name, safe='')}",
                converted_for=slicer,
            )
    # A conditional handoff must never switch to the original after review.
    if acknowledged_report is not None:
        raise HTTPException(
            status_code=409, detail="conversion_acknowledgement_required"
        )
    token = auth.create_file_download_token(session, file.id)
    return SlicerLinkRead(
        url=f"/api/v1/files/{file.id}/slicer/{token}/"
        f"{quote(file.original_filename, safe='')}",
        converted_for=None,
    )


def slicer_conversion_response(
    session: Session, file: File, request: Request, token: str
) -> Response:
    """The converted project for a slicer's token URL, once it is ready.

    A slicer cannot wait for preparation: ``slicer_url`` only hands out this
    URL for a ready conversion.
    """
    row = stored_output(session, file, DerivativeKind.PROJECT_CONVERSION)
    if row is None:
        raise HTTPException(status_code=404, detail="project_conversion_not_ready")
    review = _review(row)
    assert file.id is not None
    if not auth.verify_file_download_token(
        session, token, file.id, report_digest=review.digest
    ):
        raise HTTPException(
            status_code=409, detail="conversion_acknowledgement_required"
        )
    return stored_response(
        row,
        request,
        DeliveryPurpose.SLICER,
        filename=project_conversion.converted_filename(
            file.original_filename, review.target
        ),
        media_type=project_conversion.MEDIA_TYPE,
    )
