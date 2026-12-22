"""Which Collection a source folder files its Models and archives under.

A mirrored source files a folder under the Collection of the same path; any
other files everything under its target Collection. Mounted folders keep names
apart that differ only by case or punctuation, remote ones resolve by name.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path, PurePosixPath

from printstash_core.files import slugify
from sqlmodel import Session, col, select

from app.db.models import (
    Collection,
    ExternalLibrary,
    ExternalLibraryCollectionMode,
    File,
    Model,
)
from app.db.projections import content_changed
from app.modules.library import taxonomy


def collection_path_for(
    session: Session, library: ExternalLibrary, source_path: Path
) -> str | None:
    """Resolve the collection (raw '/'-joined) path for a scanned file.

    A single-collection source files everything in its configured target.
    """
    library_root = Path(library.root_path).expanduser().resolve(strict=False)
    source_path = source_path.expanduser().resolve(strict=False)
    if library.collection_mode == ExternalLibraryCollectionMode.MIRROR:
        try:
            rel = source_path.parent.relative_to(library_root)
        except ValueError:
            return None
        parts = [p for p in rel.parts if p not in ("", ".")]
        return "/".join(parts) if parts else None
    target = _target_home(session, library)
    return target.path if target is not None else None


class ScanHomes:
    """The Collection each folder of one scan files its Models under.

    Thousands of files share a folder. Resolving the folder for every file
    walked its whole chain, one statement per level; a remembered folder costs
    one primary-key read, which also notices a Collection trashed meanwhile and
    resolves it again (the resolver revives it, as it always has). A rollback
    can discard a Collection this scan created, so the scan forgets them all.

    Only ids are kept. Holding the rows themselves kept thousands of objects
    in the session, and every commit expired all of them: on a 16,000-file
    library that cost more than the reads it saved.
    """

    def __init__(self) -> None:
        self._by_path: dict[str, int] = {}

    def mirrored(self, session: Session, path: str) -> Collection | None:
        remembered_id = self._by_path.get(path)
        if remembered_id is not None:
            remembered = session.get(Collection, remembered_id)
            if remembered is not None and remembered.deleted_at is None:
                return remembered
        resolved = taxonomy.resolve_or_create_mirrored_collection(session, path)
        if resolved is not None and resolved.id is not None:
            self._by_path[path] = resolved.id
        return resolved

    def forget(self) -> None:
        self._by_path.clear()


def mounted_collection(session: Session, source_key: str) -> Collection | None:
    """The mirrored collection for a mounted source key's folder."""
    folder = PurePosixPath(source_key).parent.as_posix()
    if folder in {"", "."}:
        return None
    return taxonomy.resolve_or_create_mirrored_collection(session, folder)


def remote_collection_path(library: ExternalLibrary, key: str) -> str | None:
    """The mirrored folder of a remote key, below the source's own prefix."""
    if library.collection_mode != ExternalLibraryCollectionMode.MIRROR:
        return None
    prefix = library.source_prefix.strip("/")
    relative = (
        key[len(prefix) :].lstrip("/") if prefix and key.startswith(prefix) else key
    )
    parent = Path(relative).parent.as_posix()
    return None if parent in {"", "."} else parent


def remote_collection(
    session: Session, library: ExternalLibrary, source_key: str
) -> Collection | None:
    """The mirrored collection for a remote source key's folder."""
    path = remote_collection_path(library, source_key)
    return taxonomy.resolve_or_create_collection(session, path) if path else None


def _target_home(session: Session, library: ExternalLibrary) -> Collection | None:
    """A single-collection source's live target collection, if it has one."""
    if library.target_collection_id is None:
        return None
    target = session.get(Collection, library.target_collection_id)
    return target if target is not None and target.deleted_at is None else None


def mounted_archive_home(
    session: Session, library: ExternalLibrary, homes: ScanHomes
) -> Callable[[str], Collection | None]:
    """The collection a mounted archive's folder files into, as its Models'."""

    def home(source_key: str) -> Collection | None:
        if library.collection_mode != ExternalLibraryCollectionMode.MIRROR:
            return _target_home(session, library)
        folder = PurePosixPath(source_key).parent.as_posix()
        return None if folder in {"", "."} else homes.mirrored(session, folder)

    return home


def remote_archive_home(
    session: Session, library: ExternalLibrary
) -> Callable[[str], Collection | None]:
    """The collection a remote archive's folder files into."""

    def home(source_key: str) -> Collection | None:
        if library.collection_mode != ExternalLibraryCollectionMode.MIRROR:
            return _target_home(session, library)
        return remote_collection(session, library, source_key)

    return home


def repair_mirrored_collection_names(
    session: Session,
    root: Path,
    disk_paths: set[str],
    indexed: dict[str, File],
) -> None:
    """Separate old catalog rows merged by case or punctuation-insensitive slugs.

    Only a Model still filed under a slug-equivalent folder is eligible. A
    deliberate move to a different folder remains the user's choice.
    """
    collections = session.exec(select(Collection)).all()
    by_id = {collection.id: collection for collection in collections}

    def names_for(collection: Collection) -> tuple[str, ...]:
        names: list[str] = []
        seen: set[int] = set()
        current: Collection | None = collection
        while current is not None and current.id not in seen:
            if current.id is not None:
                seen.add(current.id)
            names.append(current.name)
            current = by_id.get(current.parent_id)
        return tuple(reversed(names))

    model_dirs: dict[int, set[str]] = {}
    for path, file_row in indexed.items():
        if path in disk_paths:
            relative = Path(path).parent.relative_to(root).as_posix()
            model_dirs.setdefault(file_row.model_id, set()).add(relative)

    model_collections: dict[int, int | None] = {}
    model_ids = list(model_dirs)
    for start in range(0, len(model_ids), 500):
        for model_id, collection_id in session.exec(
            select(col(Model.id), col(Model.collection_id)).where(
                col(Model.id).in_(model_ids[start : start + 500])
            )
        ).all():
            if model_id is not None:
                model_collections[model_id] = collection_id

    checked_models: set[int] = set()
    for path, file_row in indexed.items():
        if path not in disk_paths:
            continue
        if file_row.model_id in checked_models:
            continue
        checked_models.add(file_row.model_id)
        relative = Path(path).parent.relative_to(root)
        if len(model_dirs.get(file_row.model_id, ())) != 1:
            continue
        collection_id = model_collections.get(file_row.model_id)
        collection = by_id.get(collection_id)
        if collection is None:
            continue
        current_names = names_for(collection)
        if current_names == relative.parts or tuple(
            map(slugify, current_names)
        ) != tuple(map(slugify, relative.parts)):
            continue
        target = taxonomy.resolve_or_create_mirrored_collection(
            session, relative.as_posix()
        )
        if target is not None and target.id != collection_id:
            model = session.get(Model, file_row.model_id)
            if model is None:
                continue
            model.collection_id = target.id
            session.add(model)
            content_changed(session, "model", [model.id])
            session.commit()
