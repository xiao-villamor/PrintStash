"""Turn one recorded export into its files: measure, lay out, write."""

from __future__ import annotations

import os
import secrets
import shutil
from collections import Counter
from collections.abc import Callable, Sequence
from contextlib import AbstractContextManager
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO

from sqlalchemy.orm import lazyload
from sqlmodel import Session, col, select

from app.core.cancellation import checkpoint
from app.core.errors import ErrorKind, OperationError
from app.db.models import CollectionRole, File, MultipartExport, User
from app.db.models.multipart_exports import MAX_EXPORT_BEDS
from app.db.session import get_session_factory
from app.db.stored_ids import stored_id
from app.modules.identity import rbac
from app.modules.media import arranged_3mf
from app.modules.media.arranged_3mf import (
    ArrangedPart,
    MeshBounds,
    MeshInput,
    Transform,
)
from app.modules.media.canonical_3mf import output_limit
from app.modules.media.mesh_contracts import ThumbnailFailureReason
from app.modules.media.mesh_isolation import MeshWorkerError
from app.modules.media.source_preparation import reserve_sources
from app.modules.storage.artifact_content import resolve
from app.modules.storage.capacity import CapacityManager, CapacityResource
from app.schemas.multipart_exports import (
    ExportBeds,
    ExportedFile,
    ExportResult,
    LeftOutPieces,
    LeftOutReason,
)

from . import catalog, naming, requests
from .layout import Footprint, Placement, arrange
from .requests import RecordedRequest, RequestedPart

_LEFT_OUT = {
    ThumbnailFailureReason.INVALID_SOURCE: LeftOutReason.UNREADABLE,
    ThumbnailFailureReason.NO_GEOMETRY: LeftOutReason.UNREADABLE,
    ThumbnailFailureReason.UNSUPPORTED_FORMAT: LeftOutReason.UNREADABLE,
    ThumbnailFailureReason.UNSUPPORTED_CAPABILITY: LeftOutReason.UNREADABLE,
    ThumbnailFailureReason.RESOURCE_LIMIT: LeftOutReason.TOO_DETAILED,
    ThumbnailFailureReason.TIMEOUT: LeftOutReason.TOO_DETAILED,
}

Progress = Callable[[int, int], None]


@dataclass(frozen=True)
class _Work:
    set_name: str
    request: RecordedRequest
    files: dict[int, File]


@dataclass(frozen=True)
class _Piece:
    part: RequestedPart
    name: str
    source: MeshInput
    bounds: MeshBounds
    size_bytes: int

    @property
    def footprint(self) -> Footprint:
        (left, front, _), (right, back, _) = self.bounds.minimum, self.bounds.maximum
        return Footprint(right - left, back - front)


def write(export_id: str, *, progress: Progress) -> ExportResult:
    """Write every file of the export and return what they hold."""
    with get_session_factory().scoped_session() as session:
        work = _load(session, export_id)
    files = list(work.files.values())
    left_out: list[LeftOutPieces] = []
    total = sum(file.size_bytes for file in files)
    with (
        reserve_sources(
            tuple(resolve(file) for file in files), output_bytes=output_limit(total)
        ) as batch,
        _capacity(
            [CapacityResource.for_path(batch.directory, total, role="export sources")]
        ),
        batch.materialize(capacity_claimed=True) as paths,
    ):
        checkpoint(force=True)
        sources = {
            stored_id(file): MeshInput(
                path, catalog.SOURCE_FORMATS[file.file_type], file.sha256
            )
            for file, path in zip(files, paths, strict=True)
        }
        measured = dict(
            zip(
                sources,
                arranged_3mf.measure(list(sources.values()), workspace=batch.directory),
                strict=True,
            )
        )
        pieces: list[_Piece] = []
        names = naming.object_names([part.name for part in work.request.parts])
        for part, name in zip(work.request.parts, names, strict=True):
            bounds = measured[part.file_id]
            if isinstance(bounds, ThumbnailFailureReason):
                if bounds not in _LEFT_OUT:
                    raise MeshWorkerError(bounds)
                left_out.append(_left_out(part, _LEFT_OUT[bounds]))
                continue
            pieces.append(
                _Piece(
                    part,
                    name,
                    sources[part.file_id],
                    bounds,
                    work.files[part.file_id].size_bytes,
                )
            )
        beds, unplaced = _lay_out(pieces, work.request)
        left_out += unplaced
        if not beds:
            raise OperationError(
                "multipart_export_nothing_fits", kind=ErrorKind.UNPROCESSABLE
            )
        written = _write_beds(export_id, work, pieces, beds, batch.directory, progress)
    return ExportResult(export_id=export_id, exported=written, left_out=left_out)


def _load(session: Session, export_id: str) -> _Work:
    """Read the request, once its owner may still export every source in it."""
    row = session.get(MultipartExport, export_id)
    owner = session.get(User, row.owner_user_id) if row is not None else None
    if row is None or owner is None or not owner.is_active:
        raise OperationError("multipart_export_not_found", kind=ErrorKind.NOT_FOUND)
    rbac.require_multipart_model(
        session, owner, row.multipart_model_id, CollectionRole.VIEW
    )
    request = RecordedRequest.loads(row.request_json)
    offered = {
        (part.id, file.id, file.sha256)
        for part in catalog.load(session, owner, row.multipart_model_id).parts
        for file in part.files
    }
    if any(
        (part.part_id, part.file_id, part.sha256) not in offered
        for part in request.parts
    ):
        raise OperationError("multipart_export_file_unavailable", kind=ErrorKind.GONE)
    files = {
        stored_id(file): file
        for file in session.exec(
            select(File)
            .options(lazyload("*"))
            .where(col(File.id).in_({part.file_id for part in request.parts}))
        )
    }
    session.expunge_all()
    return _Work(row.name, request, files)


def _left_out(
    part: RequestedPart, reason: LeftOutReason, quantity: int | None = None
) -> LeftOutPieces:
    return LeftOutPieces(
        part=part.name, quantity=quantity or part.quantity, reason=reason
    )


def _lay_out(
    pieces: Sequence[_Piece], request: RecordedRequest
) -> tuple[list[tuple[Placement, ...]], list[LeftOutPieces]]:
    layout = arrange(
        [(piece.footprint, piece.part.quantity) for piece in pieces], request.bed
    )
    left_out = [
        _left_out(pieces[item].part, LeftOutReason.TOO_LARGE)
        for item in layout.too_large
    ]
    beds = list(layout.beds)
    if request.beds is ExportBeds.FIRST:
        others = Counter(
            placement.item for placements in beds[1:] for placement in placements
        )
        left_out += [
            _left_out(pieces[item].part, LeftOutReason.OTHER_BED, quantity)
            for item, quantity in sorted(others.items())
        ]
        beds = beds[:1]
    if len(beds) > MAX_EXPORT_BEDS:
        raise OperationError(
            "multipart_export_too_many_beds", kind=ErrorKind.UNPROCESSABLE
        )
    return beds, left_out


def transform(bounds: MeshBounds, placement: Placement) -> Transform:
    """Stand the mesh on the bed with its front-left corner at ``placement``."""
    left, front, bottom = bounds.minimum
    _right, back, _top = bounds.maximum
    if placement.turned:
        return (
            (0.0, -1.0, 0.0, placement.x_mm + back),
            (1.0, 0.0, 0.0, placement.y_mm - left),
            (0.0, 0.0, 1.0, -bottom),
        )
    return (
        (1.0, 0.0, 0.0, placement.x_mm - left),
        (0.0, 1.0, 0.0, placement.y_mm - front),
        (0.0, 0.0, 1.0, -bottom),
    )


def _write_beds(
    export_id: str,
    work: _Work,
    pieces: Sequence[_Piece],
    beds: Sequence[tuple[Placement, ...]],
    workspace: Path,
    progress: Progress,
) -> list[ExportedFile]:
    """Write every bed again: a retried Job may lay the pieces out differently."""
    directory = requests.directory(export_id)
    shutil.rmtree(directory, ignore_errors=True)
    directory.mkdir(parents=True, mode=0o700)
    written = []
    for number, placements in enumerate(beds, start=1):
        progress(number - 1, len(beds))
        placed = sorted({placement.item for placement in placements})
        parts = [
            ArrangedPart(
                pieces[item].source,
                pieces[item].name,
                tuple(
                    transform(pieces[item].bounds, placement)
                    for placement in placements
                    if placement.item == item
                ),
            )
            for item in placed
        ]
        limit = output_limit(sum(pieces[item].size_bytes for item in placed))
        with (
            _capacity(
                [
                    CapacityResource.for_path(workspace, limit, role="export writing"),
                    CapacityResource.for_path(directory, limit, role="export download"),
                ]
            ),
            arranged_3mf.prepare(
                parts, workspace=workspace, output_bytes=limit
            ) as package,
        ):
            size = _keep(package, requests.file_path(export_id, number))
        written.append(
            ExportedFile(
                number=number,
                filename=naming.filename(work.set_name, number, len(beds)),
                size_bytes=size,
            )
        )
    progress(len(beds), len(beds))
    return written


def _keep(package: BinaryIO, destination: Path) -> int:
    partial = destination.with_suffix(".partial")
    with partial.open("wb") as output:
        shutil.copyfileobj(package, output, 1024 * 1024)
        output.flush()
        os.fsync(output.fileno())
        size = output.tell()
    partial.replace(destination)
    return size


def _capacity(
    resources: list[CapacityResource],
) -> AbstractContextManager[object]:
    return CapacityManager(get_session_factory()).hold(
        f"multipart-export:{secrets.token_hex(12)}", resources, transient=True
    )
