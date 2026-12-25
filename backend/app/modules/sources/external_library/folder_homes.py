"""Which Collection a source folder files its Models and archives under.

A mirrored source files a folder under the Collection of the same path; any
other files everything under its target Collection. Mounted folders keep names
apart that differ only by case or punctuation, remote ones resolve by name.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from functools import cache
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

from .indexed_files import IndexedFile
from .pinned_tree import PinnedFile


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


@dataclass(frozen=True)
class _CatalogFolders:
    """Every Collection by the folder names that lead to it, read as columns.

    ``children`` answers as the resolver does: of two siblings with one name,
    the oldest is the folder's.
    """

    named: Mapping[int, tuple[str, int | None]]
    children: Mapping[tuple[int | None, str], int]
    trashed: frozenset[int]

    @classmethod
    def read(cls, session: Session) -> _CatalogFolders:
        rows = session.exec(
            select(
                col(Collection.id),
                Collection.name,
                Collection.parent_id,
                Collection.deleted_at,
            ).order_by(col(Collection.id).desc())
        ).all()
        named: dict[int, tuple[str, int | None]] = {}
        children: dict[tuple[int | None, str], int] = {}
        trashed: set[int] = set()
        for id_, name, parent, deleted_at in rows:
            if id_ is None:
                raise ValueError("stored collection has no id")
            named[id_] = (name, parent)
            children[parent, name] = id_
            if deleted_at is not None:
                trashed.add(id_)
        return cls(named, children, frozenset(trashed))

    def live(self, folder: tuple[str, ...]) -> int | None:
        """The Collection of *folder*, if it and every folder above are live."""
        current: int | None = None
        for name in folder:
            current = self.children.get((current, name))
            if current is None or current in self.trashed:
                return None
        return current

    def of(self, collection_id: int) -> tuple[str, ...]:
        names: list[str] = []
        seen: set[int] = set()
        current: int | None = collection_id
        while current is not None and current in self.named and current not in seen:
            seen.add(current)
            name, current = self.named[current]
            names.append(name)
        return tuple(reversed(names))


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


def mounted_archive_filing(
    session: Session, library: ExternalLibrary
) -> Callable[[int | None, tuple[str, ...]], bool]:
    """Whether a Collection already is where a mounted archive's folder files.

    Answered from one read of the Collections. A folder whose Collection is
    missing or trashed is never filed: :func:`mounted_archive_home` makes it.
    """
    if library.collection_mode != ExternalLibraryCollectionMode.MIRROR:
        target = _target_home(session, library)
        target_id = target.id if target is not None else None
        return lambda collection_id, _folder: collection_id == target_id
    folder_id = cache(_CatalogFolders.read(session).live)

    def filed(collection_id: int | None, folder: tuple[str, ...]) -> bool:
        if not folder:
            return collection_id is None
        return collection_id is not None and collection_id == folder_id(folder)

    return filed


def remote_archive_home(
    session: Session, library: ExternalLibrary
) -> Callable[[str], Collection | None]:
    """The collection a remote archive's folder files into."""

    def home(source_key: str) -> Collection | None:
        if library.collection_mode != ExternalLibraryCollectionMode.MIRROR:
            return _target_home(session, library)
        return remote_collection(session, library, source_key)

    return home


def _folder_of_each_model(
    files: Mapping[str, PinnedFile], indexed: Mapping[str, IndexedFile]
) -> dict[int, tuple[str, ...]]:
    """The one folder that holds each Model's listed files, if it is only one."""
    folders: dict[int, tuple[str, ...]] = {}
    split: set[int] = set()
    for path, record in indexed.items():
        entry = files.get(path)
        if entry is None:
            continue
        if folders.setdefault(record.model_id, entry.parent) != entry.parent:
            split.add(record.model_id)
    return {
        model_id: folder
        for model_id, folder in folders.items()
        if model_id not in split
    }


def _slugs(names: tuple[str, ...]) -> tuple[str, ...]:
    return tuple(map(slugify, names))


def repair_mirrored_collection_names(
    session: Session,
    library_id: int,
    files: Mapping[str, PinnedFile],
    indexed: Mapping[str, IndexedFile],
) -> None:
    """Separate old catalog rows merged by case or punctuation-insensitive slugs.

    Only a Model still filed under a slug-equivalent folder is eligible. A
    deliberate move to a different folder remains the user's choice. Thousands
    of Models share a folder, so each pair of folders is compared once.
    """
    homes: dict[int | None, int | None] = {
        model_id: collection_id
        for model_id, collection_id in session.exec(
            select(col(Model.id), col(Model.collection_id)).where(
                col(Model.id).in_(
                    select(File.model_id).where(File.external_library_id == library_id)
                )
            )
        ).all()
    }
    catalog = _CatalogFolders.read(session)

    @cache
    def merged(collection_id: int, folder: tuple[str, ...]) -> bool:
        names = catalog.of(collection_id)
        return names != folder and _slugs(names) == _slugs(folder)

    for model_id, folder in _folder_of_each_model(files, indexed).items():
        collection_id = homes.get(model_id)
        if collection_id is None or not merged(collection_id, folder):
            continue
        target = taxonomy.resolve_or_create_mirrored_collection(
            session, "/".join(folder)
        )
        if target is not None and target.id != collection_id:
            model = session.get(Model, model_id)
            if model is None:
                continue
            model.collection_id = target.id
            session.add(model)
            content_changed(session, "model", [model.id])
            session.commit()
