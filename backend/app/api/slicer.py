"""The part of OctoPrint's REST API that slicers call to send G-code.

``/slicer`` files into the library. ``/slicer/printers/{id}`` can also queue the
file for that printer. ``docs/slicers.md`` lists the slicer sources this follows.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from functools import partial
from pathlib import Path, PurePosixPath
from typing import Annotated
from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import JSONResponse
from pydantic import Field, TypeAdapter, ValidationError
from sqlmodel import Session
from starlette.datastructures import FormData, UploadFile

from app.api.command_execution import run_command
from app.api.slicer_access import (
    SlicerCredential,
    SlicerIdentity,
    require_slicer,
    slicer_session,
)
from app.api.slicer_replies import (
    NOT_QUEUED_KEY,
    NOT_QUEUED_LIBRARY,
    NOT_QUEUED_ROLE,
    SlicerRoute,
    plain,
)
from app.api.upload_intake import accept_staged, stage_upload
from app.api.v1.ingest_target import require_ingest_target
from app.core.config import settings
from app.db.models import IngestRequestKind, PrinterRole
from app.modules.identity import printer_rbac
from app.modules.ingestion import slicer_uploads
from app.modules.ingestion.background import GCODE_SUFFIXES
from app.modules.ingestion.slicer_labels import SourceLabelScanner, staged_context
from app.modules.ingestion.slicer_uploads import (
    AttachedRevision,
    CollectionPathInvalid,
    RevisionNote,
    StandaloneModel,
)
from app.modules.printing import slicer_prints
from app.schemas.orca import OrcaNativeContext, PlateSource

router = APIRouter(route_class=SlicerRoute, include_in_schema=False)
_answers = APIRouter(route_class=SlicerRoute)

_OCTOPRINT_API = "0.1"
_OCTOPRINT_SERVER = "1.10.0"
_OCTOPRINT_TRUE = frozenset({"true", "yes", "y", "1"})
_ARCHIVE_SUFFIX = ".gcode.3mf"
_LONGEST_FILENAME = 255
_PLATE_NUMBER = re.compile(r"[1-9][0-9]{0,8}")
_FORM_FIELDS = 32
_LONGEST_LABEL = 128
_LONGEST_NOTES = 4096
_MOST_SOURCES = 512
_PLATE_SOURCES = TypeAdapter(
    Annotated[list[PlateSource], Field(max_length=_MOST_SOURCES)]
)

Credential = Annotated[SlicerCredential, Depends(require_slicer)]


@_answers.get("/api/version")
def version(_credential: Credential) -> dict[str, str]:
    return {
        "api": _OCTOPRINT_API,
        "server": _OCTOPRINT_SERVER,
        "text": f"OctoPrint (PrintStash {settings.app_version})",
    }


@_answers.get("/api/settings")
def octoprint_settings(_credential: Credential) -> dict[str, object]:
    return {"feature": {"sdSupport": False}, "webcam": {}, "plugins": {}}


@_answers.get("/api/printer")
def printer_state(_credential: Credential) -> dict[str, object]:
    """Always ready: PrintStash queues, so a busy printer never blocks an upload."""
    raised = {"operational", "ready"}
    flags = (
        "operational",
        "ready",
        "printing",
        "paused",
        "pausing",
        "cancelling",
        "error",
        "closedOrError",
        "sdReady",
    )
    return {
        "state": {"text": "Operational", "flags": {f: f in raised for f in flags}},
        "temperature": {},
    }


@_answers.get("/api/job")
def current_job(_credential: Credential) -> dict[str, object]:
    return {
        "state": "Operational",
        "job": {"file": {"name": None}, "estimatedPrintTime": None},
        "progress": {"completion": None, "printTime": None, "printTimeLeft": None},
    }


@dataclass(frozen=True)
class SlicerUpload:
    file: UploadFile
    filename: str
    suffix: str
    collection: str | None
    wants_print: bool
    plate_index: int | None
    sources: tuple[PlateSource, ...]
    note: RevisionNote


def _text(form: FormData, name: str) -> str:
    value = form.get(name)
    return value.strip() if isinstance(value, str) else ""


def _refuse(status_code: int, code: str) -> HTTPException:
    return HTTPException(status_code=status_code, detail=code)


def _suffix(filename: str) -> str:
    if filename.lower().endswith(_ARCHIVE_SUFFIX):
        return _ARCHIVE_SUFFIX
    suffix = Path(filename).suffix.lower()
    if suffix not in GCODE_SUFFIXES:
        raise _refuse(415, "slicer_file_unsupported")
    return suffix


def _plate_index(form: FormData, suffix: str) -> int | None:
    value = _text(form, "plateindex")
    if not value or suffix != _ARCHIVE_SUFFIX:
        return None
    if not _PLATE_NUMBER.fullmatch(value):
        raise _refuse(400, "slicer_plate_invalid")
    return int(value)


def _sources(form: FormData) -> tuple[PlateSource, ...]:
    """Which library files the parts on the plate were opened from.

    A slicer that does not know sends nothing; one that sends nonsense is told.
    """
    value = _text(form, "sources")
    if not value:
        return ()
    try:
        return tuple(_PLATE_SOURCES.validate_json(value))
    except ValidationError as exc:
        raise _refuse(400, "slicer_sources_invalid") from exc


def _note(form: FormData) -> RevisionNote:
    label, notes = _text(form, "revision_label"), _text(form, "revision_notes")
    if len(label) > _LONGEST_LABEL or len(notes) > _LONGEST_NOTES:
        raise _refuse(400, "slicer_note_too_long")
    return RevisionNote(label=label or None, notes=notes or None)


def _read_form(form: FormData) -> SlicerUpload:
    file = form.get("file")
    if not isinstance(file, UploadFile) or not file.filename:
        raise _refuse(400, "slicer_file_missing")
    filename = PurePosixPath(file.filename.replace("\\", "/")).name
    if len(filename) > _LONGEST_FILENAME:
        raise _refuse(400, "slicer_path_invalid")
    suffix = _suffix(filename)
    try:
        collection = slicer_uploads.collection_path(_text(form, "path"))
    except CollectionPathInvalid as exc:
        raise _refuse(400, "slicer_path_invalid") from exc
    return SlicerUpload(
        file=file,
        filename=filename,
        suffix=suffix,
        collection=collection,
        wants_print=_text(form, "print").lower() in _OCTOPRINT_TRUE,
        plate_index=_plate_index(form, suffix),
        sources=_sources(form),
        note=_note(form),
    )


def _reason_not_queued(
    session: Session, identity: SlicerIdentity, printer_id: int | None
) -> str | None:
    if printer_id is None:
        return NOT_QUEUED_LIBRARY
    if not identity.may_ask_to_print:
        return NOT_QUEUED_KEY
    role = printer_rbac.effective_printer_role(session, identity.user, printer_id)
    if not printer_rbac.role_allows(role, PrinterRole.PRINT):
        return NOT_QUEUED_ROLE
    return None


def _uploaded(
    upload: SlicerUpload, *, printer_id: int | None, job_id: str, print_requested: bool
) -> JSONResponse:
    base = "/slicer" if printer_id is None else f"/slicer/printers/{printer_id}"
    location = f"{base}/api/files/local/{quote(upload.filename)}"
    return JSONResponse(
        status_code=201,
        headers={"Location": location},
        content={
            "files": {
                "local": {
                    "name": upload.filename,
                    "path": upload.filename,
                    "origin": "local",
                    "refs": {"resource": location},
                }
            },
            "done": True,
            "effectiveSelect": False,
            "effectivePrint": False,
            "printstash": {"job_id": job_id, "print_requested": print_requested},
        },
    )


@dataclass(frozen=True)
class SlicerPlan:
    target: AttachedRevision | StandaloneModel
    context: OrcaNativeContext
    ingestion_key: str
    not_queued: str | None


def _plan(
    session: Session,
    identity: SlicerIdentity,
    upload: SlicerUpload,
    printer_id: int | None,
    *,
    context: OrcaNativeContext,
    sha256: str,
) -> SlicerPlan:
    target = slicer_uploads.destination(
        session,
        identity.user,
        context,
        original_filename=upload.filename,
        collection=upload.collection,
        sources=upload.sources,
    )
    if isinstance(target, StandaloneModel):
        require_ingest_target(session, identity.user, target.collection)
    return SlicerPlan(
        target=target,
        context=context,
        ingestion_key=slicer_uploads.ingestion_key(
            session, user_id=identity.user_id, sha256=sha256, target=target
        ),
        not_queued=_reason_not_queued(session, identity, printer_id)
        if upload.wants_print
        else None,
    )


def _keep(
    credential: SlicerCredential, upload: SlicerUpload, printer_id: int | None
) -> Response:
    """Store the file whatever becomes of the print; say which of them happened."""
    with slicer_session(credential) as (session, identity):
        scanner = SourceLabelScanner()
        staged, size, sha256 = stage_upload(
            upload.file, upload.suffix, observer=scanner
        )
        try:
            plan = _plan(
                session,
                identity,
                upload,
                printer_id,
                context=staged_context(
                    staged, upload.filename, scanner, upload.plate_index
                ),
                sha256=sha256,
            )
        except BaseException:
            staged.unlink(missing_ok=True)
            raise
        record_print = (
            partial(
                slicer_prints.record,
                user_id=identity.user_id,
                api_key_id=identity.key_id,
                printer_id=printer_id,
                ingestion_key=plan.ingestion_key,
                plate_index=upload.plate_index,
            )
            if upload.wants_print and plan.not_queued is None and printer_id is not None
            else None
        )
        accepted = accept_staged(
            session,
            kind=IngestRequestKind.UPLOAD,
            user=identity.user,
            staged=staged,
            size=size,
            sha256=sha256,
            record_with=record_print,
            original_filename=upload.filename,
            file_type="gcode",
            **slicer_uploads.ingest_columns(
                plan.target, plan.context, plan.ingestion_key, upload.note
            ),
        )
    if plan.not_queued is not None:
        return plain(422, plan.not_queued)
    return _uploaded(
        upload,
        printer_id=printer_id,
        job_id=accepted.job_id,
        print_requested=record_print is not None,
    )


async def _receive(
    request: Request, credential: SlicerCredential, printer_id: int | None
) -> Response:
    async with request.form(max_files=1, max_fields=_FORM_FIELDS) as form:
        return await run_command(_keep, credential, _read_form(form), printer_id)


@router.post("/slicer/api/files/local")
async def upload_to_library(request: Request, credential: Credential) -> Response:
    return await _receive(request, credential, None)


@router.post("/slicer/printers/{printer_id:int}/api/files/local")
async def upload_for_printer(
    printer_id: int, request: Request, credential: Credential
) -> Response:
    return await _receive(request, credential, printer_id)


router.include_router(_answers, prefix="/slicer")
router.include_router(_answers, prefix="/slicer/printers/{printer_id:int}")
