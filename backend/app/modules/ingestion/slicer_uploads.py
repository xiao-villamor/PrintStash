"""Decide where a file sent straight from a slicer belongs."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from pathlib import Path
from typing import NotRequired, TypedDict

from sqlmodel import Session, col, select

from app.db.models import Collection, File, FileRevisionStatus, Model, User
from app.modules.ingestion import orca
from app.modules.ingestion.known_files import TrashedMatch
from app.schemas.orca import OrcaNativeContext, SourceMatch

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


def destination(
    session: Session,
    user: User,
    context: OrcaNativeContext,
    *,
    original_filename: str,
    collection: str | None,
) -> AttachedRevision | StandaloneModel:
    """Attach only to one exact source; a doubt keeps the file, on its own."""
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


class IngestColumns(TypedDict):
    model_name: str
    selection: UploadSelection
    source_hash: NotRequired[str]
    collection: NotRequired[str | None]


def ingest_columns(
    target: AttachedRevision | StandaloneModel,
    context: OrcaNativeContext,
    ingestion_key: str,
) -> IngestColumns:
    """What the ordinary upload Job needs to file these bytes there."""
    stored: dict[str, object] = context.model_dump(mode="json", exclude_unset=True)
    selection: UploadSelection = {
        "native_context": stored,
        "ingestion_key": ingestion_key,
        "trashed_match": TrashedMatch.IGNORE.value,
    }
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
