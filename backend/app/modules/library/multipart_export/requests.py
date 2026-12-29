"""What a user asked to export: checked, previewed and recorded as one Job.

The record's id is a digest of the owner and everything asked for, sources
included. Asking again while the Job runs, or while its files are still
kept, therefore answers with that same Job.
"""

from __future__ import annotations

import hashlib
import json
from collections import Counter
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path

from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, col, select

from app.core.config import settings
from app.core.errors import ErrorKind, OperationError
from app.core.time import ensure_utc, utcnow
from app.db.models import (
    ACTIVE_JOB_STATES,
    CollectionRole,
    Job,
    JobKind,
    MultipartExport,
    User,
)
from app.db.models.multipart_exports import MAX_EXPORT_BEDS
from app.db.stored_ids import stored_id
from app.db.transactions import begin_write
from app.modules.identity import rbac
from app.modules.work import service as work_service
from app.schemas.jobs import JobAccepted
from app.schemas.multipart_exports import (
    MAX_COPIES,
    ExportBedRead,
    ExportBeds,
    ExportLayoutRequest,
    ExportPiecesRead,
    ExportPlanRead,
    ExportRequest,
)

from . import catalog
from .catalog import ExportFile
from .layout import Bed, Footprint, arrange

KEPT_FOR = timedelta(hours=24)
MAX_KEPT_PER_USER = 10
MAX_SOURCE_BYTES = 1024 * 1024 * 1024
_SUBJECT = "multipart_export/"


@dataclass(frozen=True)
class RequestedPart:
    """One part of a recorded request, as the Job reads it back."""

    part_id: int
    file_id: int
    sha256: str
    name: str
    quantity: int


@dataclass(frozen=True)
class RecordedRequest:
    parts: tuple[RequestedPart, ...]
    bed: Bed
    beds: ExportBeds

    def dumps(self) -> str:
        return json.dumps(
            {
                "parts": [vars(part) for part in self.parts],
                "bed": vars(self.bed),
                "beds": self.beds.value,
            },
            separators=(",", ":"),
            sort_keys=True,
        )

    @classmethod
    def loads(cls, value: str) -> RecordedRequest:
        stored = json.loads(value)
        return cls(
            parts=tuple(RequestedPart(**part) for part in stored["parts"]),
            bed=Bed(**stored["bed"]),
            beds=ExportBeds(stored["beds"]),
        )


@dataclass(frozen=True)
class _Chosen:
    part: RequestedPart
    file: ExportFile


def subject_key(export_id: str) -> str:
    return f"{_SUBJECT}{export_id}"


def export_id_of(subject: str) -> str:
    return subject.removeprefix(_SUBJECT)


def directory(export_id: str) -> Path:
    return root() / export_id


def root() -> Path:
    return Path(settings.staging_dir) / "_exports"


def file_path(export_id: str, number: int) -> Path:
    return directory(export_id) / f"{number}.3mf"


def options(session: Session, user: User, multipart_model_id: int) -> catalog.Catalog:
    rbac.require_multipart_model(session, user, multipart_model_id, CollectionRole.VIEW)
    return catalog.load(session, user, multipart_model_id)


def _refuse(code: str) -> OperationError:
    return OperationError(code, kind=ErrorKind.UNPROCESSABLE)


def _choose(
    session: Session, user: User, multipart_model_id: int, wanted: ExportLayoutRequest
) -> list[_Chosen]:
    """Resolve the selection against what ``user`` may export right now."""
    offered = {
        part.id: part for part in options(session, user, multipart_model_id).parts
    }
    if len({selection.part_id for selection in wanted.parts}) != len(wanted.parts):
        raise _refuse("multipart_export_part_repeated")
    if sum(selection.quantity for selection in wanted.parts) > MAX_COPIES:
        raise _refuse("multipart_export_too_many_copies")
    chosen = []
    for selection in wanted.parts:
        part = offered.get(selection.part_id)
        file = next(
            (
                file
                for file in (part.files if part is not None else ())
                if file.id == selection.file_id
            ),
            None,
        )
        if part is None or file is None:
            raise _refuse("multipart_export_file_unavailable")
        requested = RequestedPart(
            part.id, file.id, file.sha256, part.name, selection.quantity
        )
        chosen.append(_Chosen(requested, file))
    sizes = {choice.file.id: choice.file.size_bytes for choice in chosen}
    if sum(sizes.values()) > MAX_SOURCE_BYTES:
        raise _refuse("multipart_export_sources_too_large")
    return chosen


def _bed(wanted: ExportLayoutRequest) -> Bed:
    return Bed(wanted.bed_width_mm, wanted.bed_depth_mm, wanted.spacing_mm)


def _plan(chosen: list[_Chosen], bed: Bed) -> ExportPlanRead:
    measured = [
        (choice.part, Footprint(*choice.file.footprint))
        for choice in chosen
        if choice.file.footprint is not None
    ]
    layout = arrange([(footprint, part.quantity) for part, footprint in measured], bed)
    if len(layout.beds) > MAX_EXPORT_BEDS:
        raise _refuse("multipart_export_too_many_beds")
    return ExportPlanRead(
        beds=[
            ExportBedRead(
                pieces=[
                    ExportPiecesRead(
                        part_id=measured[item][0].part_id, quantity=quantity
                    )
                    for item, quantity in sorted(
                        Counter(placement.item for placement in placements).items()
                    )
                ]
            )
            for placements in layout.beds
        ],
        too_large=[measured[item][0].part_id for item in layout.too_large],
        unmeasured=[
            choice.part.part_id for choice in chosen if choice.file.footprint is None
        ],
    )


def plan(
    session: Session, user: User, multipart_model_id: int, wanted: ExportLayoutRequest
) -> ExportPlanRead:
    """How the selection would be laid out, from the sizes already measured."""
    return _plan(_choose(session, user, multipart_model_id, wanted), _bed(wanted))


def create(
    session: Session, user: User, multipart_model_id: int, wanted: ExportRequest
) -> JobAccepted:
    """Record the export and its Job, or return the Job that already does it.

    An ``IntegrityError`` means the same request committed first elsewhere.
    """
    try:
        accepted = _record(session, user, multipart_model_id, wanted)
    except IntegrityError:
        session.rollback()
        accepted = _record(session, user, multipart_model_id, wanted)
    work_service.dispatch(accepted.job_id, JobKind.LIBRARY_MULTIPART_EXPORT)
    return accepted


def _record(
    session: Session, user: User, multipart_model_id: int, wanted: ExportRequest
) -> JobAccepted:
    begin_write(session, immediate=True)
    aggregate = rbac.require_multipart_model(
        session, user, multipart_model_id, CollectionRole.VIEW
    )
    chosen = _choose(session, user, multipart_model_id, wanted)
    planned = _plan(chosen, _bed(wanted))
    if not planned.beds and not planned.unmeasured:
        raise _refuse("multipart_export_nothing_fits")
    request = RecordedRequest(
        tuple(choice.part for choice in chosen), _bed(wanted), wanted.beds
    ).dumps()
    owner_id = stored_id(user)
    export_id = hashlib.sha256(
        json.dumps([owner_id, multipart_model_id, aggregate.name, request]).encode()
    ).hexdigest()
    now = utcnow()
    row = session.exec(
        select(MultipartExport).where(MultipartExport.id == export_id).with_for_update()
    ).first()
    job = session.get(Job, row.job_id) if row is not None and row.job_id else None
    if row is not None and job is not None:
        if job.state in ACTIVE_JOB_STATES or is_kept(row):
            session.rollback()
            return JobAccepted(job_id=job.id, state=job.state)
    if row is None:
        row = MultipartExport(
            id=export_id,
            owner_user_id=owner_id,
            multipart_model_id=multipart_model_id,
            name=aggregate.name,
            request_json=request,
            created_at=now,
            expires_at=now + KEPT_FOR,
        )
    row.file_count = 0
    row.created_at = now
    row.expires_at = now + KEPT_FOR
    row.job_id = work_service.request(
        session,
        definition=JobKind.LIBRARY_MULTIPART_EXPORT,
        subject_key=subject_key(export_id),
        owner_user_id=owner_id,
        status={"current_item": aggregate.name},
    )
    session.add(row)
    session.flush()
    _expire_older(session, owner_id)
    job_id = row.job_id
    session.commit()
    return JobAccepted(job_id=job_id)


def is_kept(row: MultipartExport) -> bool:
    """Whether every file of the export can still be downloaded."""
    return (
        row.file_count > 0
        and ensure_utc(row.expires_at) > utcnow()
        and all(
            file_path(row.id, number).is_file()
            for number in range(1, row.file_count + 1)
        )
    )


def _expire_older(session: Session, owner_id: int) -> None:
    older = session.exec(
        select(MultipartExport)
        .where(
            MultipartExport.owner_user_id == owner_id,
            MultipartExport.file_count > 0,
            MultipartExport.expires_at > utcnow(),
        )
        .order_by(
            col(MultipartExport.created_at).desc(), col(MultipartExport.id).desc()
        )
        .offset(MAX_KEPT_PER_USER)
    ).all()
    for row in older:
        row.expires_at = utcnow()
        session.add(row)
