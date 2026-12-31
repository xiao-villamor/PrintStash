"""Decide where a file sent straight from a slicer belongs."""

from __future__ import annotations

import hashlib
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import NotRequired, TypedDict

from sqlmodel import Session, col, select

from app.db.models import (
    Collection,
    CollectionRole,
    File,
    FileRevisionStatus,
    FileType,
    Model,
    User,
)
from app.db.scopes import live
from app.modules.identity import rbac
from app.modules.ingestion import orca
from app.modules.ingestion.known_files import TrashedMatch
from app.modules.library.model_views.access import accessible_live_model_ids_stmt
from app.schemas.orca import OrcaNativeContext, PlateSource, SourceMatch

_LONGEST_PATH = 1024


class CollectionPathInvalid(ValueError):
    pass


@dataclass(frozen=True)
class AttachedRevision:
    model_hash: str
    model_name: str
    design_version_id: int

    @property
    def identity(self) -> str:
        return f"design_version/{self.design_version_id}"


@dataclass(frozen=True)
class StandaloneModel:
    model_name: str
    collection: str | None
    ambiguous: bool

    @property
    def identity(self) -> str:
        return f"collection/{self.collection or ''}"


def collection_path(folder: str) -> str | None:
    """Read the folder a slicer sends before the file name as a Collection path."""
    segments = [part.strip() for part in folder.replace("\\", "/").split("/")]
    named = [part for part in segments if part]
    if any(part in {".", ".."} for part in named):
        raise CollectionPathInvalid(folder)
    path = "/".join(named)
    if len(path) > _LONGEST_PATH:
        raise CollectionPathInvalid(folder)
    return path or None


def _home(session: Session, model: Model) -> str | None:
    if model.collection_id is None:
        return None
    return session.get_one(Collection, model.collection_id).path


def _stem(original_filename: str) -> str:
    name = original_filename
    if name.lower().endswith(".gcode.3mf"):
        name = name[: -len(".3mf")]
    return Path(name).stem


@dataclass(frozen=True)
class RevisionNote:
    """What the person at the slicer wrote about the G-code they were making."""

    label: str | None = None
    notes: str | None = None


def _known_origin(
    session: Session,
    user: User,
    context: OrcaNativeContext,
    sources: Sequence[PlateSource],
) -> AttachedRevision | None:
    """The one Design Version every part was opened from, when the slicer knows it.

    The G-code decides which parts are on it. A part without a source, or parts
    of several designs, leave the choice to the file names. A part is also known by
    the Revision whose project it was opened from.
    """
    parts = _printed_parts(context)
    ids = {source.file_id for source in sources if source.name in parts}
    if not parts or parts - {source.name for source in sources}:
        return None
    rows = session.exec(
        select(File, Model)
        .join(Model, col(Model.id) == col(File.model_id))
        .where(
            col(File.id).in_(ids),
            col(File.file_type).in_({*orca.SOURCE_FILE_TYPES, FileType.GCODE}),
            col(File.model_id).in_(accessible_live_model_ids_stmt(session, user)),
            live(File),
        )
    ).all()
    if len(rows) != len(ids):
        return None
    if len({source.design_version_id for source, _ in rows}) != 1:
        return None
    source, model = rows[0]
    role = rbac.effective_collection_role(session, user, model.collection_id)
    if not rbac.role_allows(role, CollectionRole.EDIT):
        return None
    return AttachedRevision(
        model_hash=model.hash,
        model_name=model.name,
        design_version_id=source.design_version_id,
    )


def _printed_parts(context: OrcaNativeContext) -> set[str]:
    if context.classification == "single_object" and context.source.filename:
        return {context.source.filename}
    labels = context.source.object_labels
    if len({label.object_id for label in labels}) != context.source.object_count:
        return set()
    return {label.name for label in labels}


def destination(
    session: Session,
    user: User,
    context: OrcaNativeContext,
    *,
    original_filename: str,
    collection: str | None,
    sources: Sequence[PlateSource] = (),
) -> AttachedRevision | StandaloneModel:
    """Attach only to one exact source; a doubt keeps the file, on its own."""
    known = _known_origin(session, user, context, sources)
    if known is not None:
        return known
    resolution = orca.resolve_source_model(session, user, context)
    versions = resolution.design_version_ids
    if resolution.model is not None and len(versions) == 1:
        return AttachedRevision(
            model_hash=resolution.model.hash,
            model_name=resolution.model.name,
            design_version_id=versions[0],
        )
    rivals = resolution.candidates or (
        (resolution.model,) if resolution.model is not None else ()
    )
    if collection is None and rivals:
        collection = _home(session, min(rivals, key=lambda model: model.id or 0))
    return StandaloneModel(
        model_name=_stem(original_filename),
        collection=collection,
        ambiguous=bool(rivals),
    )


def ingestion_key(
    session: Session,
    *,
    user_id: int,
    sha256: str,
    target: AttachedRevision | StandaloneModel,
) -> str:
    """The same bytes sent twice are one Revision, unless the first was trashed."""
    key = hashlib.sha256(
        f"slicer-v1:{user_id}:{sha256}:{target.identity}".encode()
    ).hexdigest()
    while True:
        held = session.exec(
            select(File.id, File.deleted_at, Model.deleted_at)
            .join(Model, col(Model.id) == col(File.model_id))
            .where(File.ingestion_key == key)
        ).first()
        if held is None or (held[1] is None and held[2] is None):
            return key
        key = hashlib.sha256(f"{key}:{held[0]}".encode()).hexdigest()


class UploadSelection(TypedDict):
    """What the upload Job reads from its request besides the bytes."""

    native_context: dict[str, object]
    ingestion_key: str
    trashed_match: str
    design_version_id: NotRequired[int]
    revision_status: NotRequired[str]
    revision_label: NotRequired[str]
    revision_notes: NotRequired[str]


class IngestColumns(TypedDict):
    model_name: str
    selection: UploadSelection
    source_hash: NotRequired[str]
    collection: NotRequired[str | None]


def ingest_columns(
    target: AttachedRevision | StandaloneModel,
    context: OrcaNativeContext,
    ingestion_key: str,
    note: RevisionNote,
) -> IngestColumns:
    """What the ordinary upload Job needs to file these bytes there."""
    stored: dict[str, object] = context.model_dump(mode="json", exclude_unset=True)
    selection: UploadSelection = {
        "native_context": stored,
        "ingestion_key": ingestion_key,
        "trashed_match": TrashedMatch.IGNORE.value,
    }
    if note.label is not None:
        selection["revision_label"] = note.label
    if note.notes is not None:
        selection["revision_notes"] = note.notes
    if isinstance(target, AttachedRevision):
        return {
            "model_name": target.model_name,
            "source_hash": target.model_hash,
            "selection": {
                **selection,
                "design_version_id": target.design_version_id,
                "revision_status": FileRevisionStatus.NEEDS_TEST.value,
            },
        }
    if target.ambiguous:
        stored["source_match"] = SourceMatch.AMBIGUOUS.value
    return {
        "model_name": target.model_name,
        "collection": target.collection,
        "selection": selection,
    }
