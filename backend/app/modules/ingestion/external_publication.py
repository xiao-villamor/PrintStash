"""Publish Artifacts to a bound mounted source and verify their adoption."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from sqlmodel import Session

from app.db.models import ExternalLibrary, File, LibrarySourceKind
from app.db.session import get_session_factory
from app.db.stored_ids import stored_id
from app.modules.library.source_tombstones import PendingWriteback
from app.modules.sources.root_binding import (
    ExternalRootBindingError,
    assert_root_binding,
    expected_root_marker,
)
from app.modules.storage.storage_backend.contracts import (
    CreationReceipt,
    StorageCollisionError,
)
from app.modules.storage.storage_backend.local import LocalStorageBackend


def bound_library(
    session: Session, library_id: int, *, writing: bool, refresh: bool = False
) -> ExternalLibrary:
    """The external library a destination writes into, proven still bound.

    External roots are independently owned from the active vault backend.
    A write-back revalidates the durable marker before reserving a version or
    publishing bytes so a remount/replacement cannot receive a write. Indexing
    in place writes nothing into the source: its scan pins the root itself.
    """
    library = session.get(ExternalLibrary, library_id, populate_existing=refresh)
    if library is None:
        raise ExternalRootBindingError("unbound", "external_library_missing")
    if writing and library.source_kind != LibrarySourceKind.MOUNTED:
        raise ExternalRootBindingError("read_only", "remote_writeback_disabled")
    if writing or library.writeback_enabled:
        assert_root_binding(library)
    return library


@dataclass(frozen=True)
class Writeback:
    receipt: CreationReceipt
    _backend: LocalStorageBackend
    _claim: PendingWriteback | None

    def adopt(self, session: Session, file: File) -> None:
        if self._claim is None:
            return
        library = bound_library(
            session, self._claim.library_id, writing=True, refresh=True
        )
        root = Path(library.root_path).expanduser().resolve(strict=False)
        if root / self._claim.source_key != Path(file.path):
            raise ExternalRootBindingError("mismatch", "path_outside_library_root")
        if (
            self.receipt.key != file.path
            or not self.receipt.proves_local_digest(file.sha256)
            or not self._backend.creation_matches(self.receipt)
        ):
            raise StorageCollisionError("writeback_destination_changed")
        self._claim.adopt(session, file)

    def rollback(self) -> None:
        if self._claim is None:
            return
        with get_session_factory().session() as verification:
            if not self._claim.pending(verification):
                return
        self._backend.rollback_create(self.receipt)


def publish(
    session: Session,
    library: ExternalLibrary,
    *,
    staged_path: Path,
    key: str,
    sha256: str,
    manual_promotion_only: bool,
) -> Writeback:
    root = Path(library.root_path).expanduser().resolve(strict=False)
    backend = LocalStorageBackend(
        external_roots=(root,),
        external_root_bindings={root: expected_root_marker(library)},
    )
    claim = None
    if manual_promotion_only:
        claim = PendingWriteback(
            stored_id(library), Path(key).relative_to(root).as_posix(), sha256
        )
        claim.reserve(session)
        session.commit()
    receipt = backend.move_in(staged_path, key, expected_sha256=sha256)
    return Writeback(receipt, backend, claim)
