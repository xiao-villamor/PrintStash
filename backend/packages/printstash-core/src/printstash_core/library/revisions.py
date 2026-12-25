"""Delete a live G-code Revision without losing its Design Version's recommendation.

The adapter authorizes and locks the Model before supplying its live Artifacts.
The operation owns the transaction; storage cleanup is deliberately not part of
soft deletion. Adapters record product-specific tombstones in the same commit.
"""

from __future__ import annotations

from dataclasses import dataclass
from types import TracebackType
from typing import Protocol


class RevisionError(ValueError):
    """Stable business error, translated to the transport's error vocabulary."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class RevisionSnapshot:
    id: int
    version: int
    file_type: str
    is_recommended: bool
    # Recommendation is scoped to one Design Version; promotion never crosses it.
    design_version_id: int


@dataclass(frozen=True)
class RevisionState:
    thumbnail_file_id: int | None
    files: tuple[RevisionSnapshot, ...]

    def promotion_after(self, file_id: int, design_version_id: int) -> int | None:
        """The Revision that takes the version's recommendation once *file_id* goes.

        Only G-code of the same Design Version is considered.
        """
        newest: RevisionSnapshot | None = None
        for file in self.files:
            if (
                file.id == file_id
                or file.file_type != "gcode"
                or file.design_version_id != design_version_id
            ):
                continue
            if file.is_recommended:
                return None
            if newest is None or file.version > newest.version:
                newest = file
        return newest.id if newest is not None else None

    def deletion(self, file_id: int) -> RevisionDeletion:
        target = next((file for file in self.files if file.id == file_id), None)
        if target is None:
            raise RevisionError("file_not_found")
        if target.file_type != "gcode":
            raise RevisionError("revision_not_supported")
        return RevisionDeletion(
            file_id=file_id,
            promote_file_id=self.promotion_after(file_id, target.design_version_id),
            clear_thumbnail=self.thumbnail_file_id == file_id,
        )


@dataclass(frozen=True)
class RevisionDeletion:
    file_id: int
    promote_file_id: int | None
    clear_thumbnail: bool


class RevisionUnitOfWork(Protocol):
    """One authorized transaction, usable from HTTP or a worker.

    ``load`` rejects missing/trashed Models and unauthorized actors, locks the
    Model, and returns only its live Artifacts within the adapter's validated
    product scope. ``apply`` stages the deletion, clears the old recommendation
    before promoting its successor, and records local lifecycle effects.
    Only ``commit`` commits. Exiting after any failure rolls back pending SQL;
    no operation deletes stored bytes.
    """

    def __enter__(self) -> RevisionUnitOfWork: ...
    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None: ...
    def load(self, model_id: int) -> RevisionState: ...
    def apply(self, deletion: RevisionDeletion) -> None: ...
    def commit(self) -> None: ...


def delete_revision(
    model_id: int, file_id: int, *, uow: RevisionUnitOfWork
) -> RevisionDeletion:
    """Soft-delete one Revision and promote the newest surviving G-code if needed.

    The successor comes from the deleted Revision's own Design Version: each
    version keeps exactly one recommended Revision while it has live G-code.
    """
    with uow:
        deletion = uow.load(model_id).deletion(file_id)
        uow.apply(deletion)
        uow.commit()
        return deletion
