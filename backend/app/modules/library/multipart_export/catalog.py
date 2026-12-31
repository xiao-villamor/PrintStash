"""The files of a Multipart Model that one user may export."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass

from sqlalchemy.orm import lazyload
from sqlmodel import Session, col, select

from app.db.models import (
    File,
    FileType,
    Metadata,
    Model,
    MultipartModelChoice,
    MultipartPart,
    User,
)
from app.db.scopes import live
from app.db.stored_ids import stored_id
from app.modules.identity import rbac
from app.modules.media.canonical_3mf import SourceFormat
from app.schemas.multipart_exports import (
    ExportFileRead,
    ExportOptionsRead,
    ExportPartRead,
    ExportRefusal,
)

SOURCE_FORMATS = {
    FileType.STL: SourceFormat.STL,
    FileType.THREE_MF: SourceFormat.THREE_MF,
}
_PREFERENCE = {file_type: rank for rank, file_type in enumerate(SOURCE_FORMATS)}
_NOT_SOURCES = (FileType.GCODE, FileType.RESIN)


@dataclass(frozen=True)
class ExportFile:
    id: int
    model_name: str
    filename: str
    size_bytes: int
    sha256: str
    footprint: tuple[float, float] | None

    def read(self) -> ExportFileRead:
        width, depth = self.footprint or (None, None)
        return ExportFileRead(
            id=self.id,
            model_name=self.model_name,
            filename=self.filename,
            width_mm=width,
            depth_mm=depth,
        )


@dataclass(frozen=True)
class ExportPart:
    id: int
    name: str
    quantity: int
    files: tuple[ExportFile, ...]
    has_sources: bool

    def read(self) -> ExportPartRead:
        reason = None
        if not self.files:
            reason = (
                ExportRefusal.UNSUPPORTED_FORMAT
                if self.has_sources
                else ExportRefusal.NO_MESH
            )
        return ExportPartRead(
            id=self.id,
            name=self.name,
            quantity=self.quantity,
            files=[file.read() for file in self.files],
            reason=reason,
        )


@dataclass(frozen=True)
class Catalog:
    parts: tuple[ExportPart, ...]
    unavailable_parts: int

    def read(self) -> ExportOptionsRead:
        return ExportOptionsRead(
            parts=[part.read() for part in self.parts],
            unavailable_parts=self.unavailable_parts,
        )


def quantities(session: Session, multipart_model_id: int) -> dict[int, int]:
    """Copies of each part one whole set needs, whoever can see its Models."""
    return {
        stored_id(part): part.quantity
        for part in session.exec(
            select(MultipartPart)
            .where(MultipartPart.multipart_model_id == multipart_model_id)
            .order_by(col(MultipartPart.id))
        )
    }


def load(session: Session, user: User, multipart_model_id: int) -> Catalog:
    """Every part with a Model ``user`` can see, and the files it could print.

    A choice pinned to one Artifact offers that Artifact; any other offers the
    sources of its Model's active design. The caller has already checked that
    ``user`` may view the set.
    """
    parts = session.exec(
        select(MultipartPart)
        .where(MultipartPart.multipart_model_id == multipart_model_id)
        .order_by(col(MultipartPart.sort_order).asc(), col(MultipartPart.id).asc())
    ).all()
    scope = MultipartModelChoice.multipart_model_id == multipart_model_id
    choices: dict[int, list[MultipartModelChoice]] = defaultdict(list)
    for choice in session.exec(
        select(MultipartModelChoice)
        .where(scope)
        .order_by(
            col(MultipartModelChoice.sort_order).asc(),
            col(MultipartModelChoice.id).asc(),
        )
    ):
        choices[choice.multipart_part_id].append(choice)
    models = _visible_models(session, user, multipart_model_id)
    sources = _sources(session, multipart_model_id)
    listed: list[ExportPart] = []
    for part in parts:
        offered: dict[int, tuple[FileType, ExportFile]] = {}
        visible = False
        for choice in choices[stored_id(part)]:
            model = models.get(choice.model_id)
            if model is None:
                continue
            rows = [
                (file, footprint)
                for file, footprint in sources[choice.model_id]
                if (
                    file.id == choice.source_file_id
                    if choice.source_file_id is not None
                    else model.active_design_version_id
                    in (None, file.design_version_id)
                )
            ]
            visible = visible or choice.source_file_id is None or bool(rows)
            for file, footprint in rows:
                offered.setdefault(
                    stored_id(file),
                    (
                        file.file_type,
                        ExportFile(
                            id=stored_id(file),
                            model_name=model.name,
                            filename=file.original_filename,
                            size_bytes=file.size_bytes,
                            sha256=file.sha256,
                            footprint=footprint,
                        ),
                    ),
                )
        if visible:
            listed.append(
                ExportPart(
                    id=stored_id(part),
                    name=part.name,
                    quantity=part.quantity,
                    files=tuple(
                        file
                        for file_type, file in offered.values()
                        if file_type in SOURCE_FORMATS
                    ),
                    has_sources=bool(offered),
                )
            )
    return Catalog(tuple(listed), len(parts) - len(listed))


def _visible_models(
    session: Session, user: User, multipart_model_id: int
) -> dict[int, Model]:
    statement = (
        select(Model)
        .options(lazyload("*"))
        .where(
            col(Model.id).in_(
                select(MultipartModelChoice.model_id).where(
                    MultipartModelChoice.multipart_model_id == multipart_model_id
                )
            ),
            live(Model),
        )
    )
    if not user.is_superuser:
        statement = statement.where(
            col(Model.collection_id).in_(
                rbac.accessible_collection_ids_stmt(session, user)
            )
        )
    return {stored_id(model): model for model in session.exec(statement)}


def _sources(
    session: Session, multipart_model_id: int
) -> dict[int, list[tuple[File, tuple[float, float] | None]]]:
    """Live source Artifacts of the set's Models, the suggested ones first."""
    rows = session.exec(
        select(File, Metadata.bbox_x_mm, Metadata.bbox_y_mm)
        .outerjoin(Metadata, col(Metadata.file_id) == col(File.id))
        .options(lazyload("*"))
        .where(
            col(File.model_id).in_(
                select(MultipartModelChoice.model_id).where(
                    MultipartModelChoice.multipart_model_id == multipart_model_id
                )
            ),
            live(File),
            col(File.file_type).not_in(_NOT_SOURCES),
        )
    ).all()
    sources: dict[int, list[tuple[File, tuple[float, float] | None]]] = defaultdict(
        list
    )
    for file, width, depth in sorted(
        rows,
        key=lambda row: (
            _PREFERENCE.get(row[0].file_type, len(_PREFERENCE)),
            -row[0].version,
        ),
    ):
        measured = None if width is None or depth is None else (width, depth)
        sources[file.model_id].append((file, measured))
    return sources
