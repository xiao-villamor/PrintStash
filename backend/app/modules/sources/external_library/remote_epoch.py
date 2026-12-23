"""One complete pass over a remote listing, remembered across slices.

A listing arrives page by page, over several Jobs. The epoch records every key
observed so far, so absence is judged only once the listing is complete, and
against everything the pass saw rather than its last page.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable, Collection
from dataclasses import dataclass

from sqlalchemy import ColumnElement, exists, func
from sqlmodel import Session, col, select

from app.core.time import utcnow
from app.db.models import (
    ArchiveMember,
    ExternalLibrary,
    ExternalLibraryCheckpoint,
    ExternalLibraryObservation,
    ExternalLibraryTombstone,
    File,
    SourceArchive,
)
from app.db.scopes import live

from .. import archived_models, source_archives
from ..absence_guard import AbsenceVerdict
from ..library_source import SourceEntry
from ..remote_discovery import key_hash
from .retirement import RetirementProposal
from .summary import MISSING_SAMPLE, ScanSummary


def is_archived() -> ColumnElement[bool]:
    """Whether a File is a model inside an archive (reconciled per archive)."""
    return exists().where(col(ArchiveMember.file_id) == col(File.id))


@dataclass(frozen=True)
class RemoteEpoch:
    """The pass a library is on: its durable cursor and what it observed."""

    session: Session
    library_id: int
    checkpoint: ExternalLibraryCheckpoint

    @classmethod
    def current(
        cls, session: Session, library: ExternalLibrary, library_id: int
    ) -> RemoteEpoch:
        """The unfinished epoch, or a new one.

        A checkpoint written before observations had their own table cannot be
        resumed, so it is replaced like a finished one.
        """
        checkpoint = session.exec(
            select(ExternalLibraryCheckpoint).where(
                ExternalLibraryCheckpoint.library_id == library.id
            )
        ).first()
        if (
            checkpoint is None
            or checkpoint.complete
            or checkpoint.observed_keys_json != "[]"
            or (checkpoint.cursor is not None and checkpoint.cursor.startswith("["))
        ):
            if checkpoint is not None:
                session.delete(checkpoint)
                session.flush()
            checkpoint = ExternalLibraryCheckpoint(
                library_id=library_id, epoch=uuid.uuid4().hex
            )
            session.add(checkpoint)
            session.flush()
        return cls(session, library_id, checkpoint)

    @property
    def checkpoint_id(self) -> int:
        if self.checkpoint.id is None:
            raise RuntimeError("remote epoch has no stored checkpoint")
        return self.checkpoint.id

    def observe(self, key: str, file_row: File | None) -> None:
        """Record that the source holds *key*, once however often it is listed."""
        observation = self.session.exec(
            select(ExternalLibraryObservation).where(
                ExternalLibraryObservation.checkpoint_id == self.checkpoint_id,
                ExternalLibraryObservation.key_hash == key_hash(key),
            )
        ).first()
        if observation is None:
            observation = ExternalLibraryObservation(
                checkpoint_id=self.checkpoint_id, key_hash=key_hash(key)
            )
        observation.file_id = file_row.id if file_row is not None else None
        self.session.add(observation)

    def resume_after(self, cursor: str) -> None:
        """Commit the work so far together with where a restart continues."""
        self.checkpoint.cursor = cursor
        self.checkpoint.updated_at = utcnow()
        self.session.add(self.checkpoint)
        self.session.commit()

    def seen_archives(self) -> set[str]:
        """Archives recorded in this epoch; each carries the epoch's stamp."""
        return set(
            self.session.exec(
                select(SourceArchive.source_key).where(
                    SourceArchive.library_id == self.library_id,
                    SourceArchive.observed_scan == self.checkpoint.epoch,
                )
            ).all()
        )

    def _observed(self) -> ColumnElement[bool]:
        return exists().where(
            col(ExternalLibraryObservation.checkpoint_id) == self.checkpoint_id,
            col(ExternalLibraryObservation.file_id) == col(File.id),
        )

    def move_origin(
        self, entry: SourceEntry, listed_keys: Collection[str]
    ) -> Callable[[str], File | None]:
        """Find the indexed row a new remote key's bytes used to live at.

        A remote listing arrives page by page, so absence is only certain at
        the end of an epoch. A row qualifies as the origin of a move when it
        holds the same bytes, is not listed on this page and has not been
        observed in this epoch. If its old key turns up later after all, that
        key is indexed as a copy: identities may swap between identical files,
        but nothing is lost or removed.
        """

        def origin(digest: str) -> File | None:
            candidates = self.session.exec(
                select(File)
                .where(
                    File.external_library_id == self.library_id,
                    live(File),
                    File.size_bytes == entry.size,
                    File.sha256 == digest,
                    col(File.source_key).is_not(None),
                    File.source_key != entry.key,
                    ~self._observed(),
                )
                .order_by(col(File.id))
            ).all()
            return next(
                (row for row in candidates if row.source_key not in listed_keys), None
            )

        return origin

    def observed_nothing(self) -> bool:
        """Whether the whole epoch listed no file or archive to index."""
        count = self.session.exec(
            select(func.count())
            .select_from(ExternalLibraryObservation)
            .where(
                ExternalLibraryObservation.checkpoint_id == self.checkpoint_id,
            )
        ).one()
        return count == 0

    def conclude(
        self,
        library: ExternalLibrary,
        summary: ScanSummary,
        outcome: archived_models.ArchiveOutcome,
        *,
        indexing: bool,
    ) -> None:
        """Judge what the finished epoch did not observe, and retire or propose it.

        A tombstoned key was removed by a person already, so it is neither
        indexed nor missing. Judging consumes any approval either way.
        """
        session = self.session
        suppressed = exists().where(
            col(ExternalLibraryTombstone.library_id) == self.library_id,
            col(ExternalLibraryTombstone.source_key) == col(File.source_key),
            col(ExternalLibraryTombstone.cleared_at).is_(None),
        )
        indexed = (
            File.external_library_id == self.library_id,
            live(File),
            col(File.source_key).is_not(None),
            ~suppressed,
            ~is_archived(),
        )
        unseen = ~self._observed()
        count = select(func.count()).select_from(File).where(*indexed)
        indexed_files = session.exec(count).one()
        missing_files = session.exec(count.where(unseen)).one()
        archives = archived_models.indexed_archives(session, self.library_id)
        proposal = RetirementProposal.compare(
            indexed_files=indexed_files,
            missing_files=missing_files,
            archives=archives,
            present_archives=self.seen_archives() if indexing else (),
            indexing=indexing,
        )
        verdict = proposal.verdict(approved=library.approved_removal_count)
        blocked = verdict is AbsenceVerdict.BLOCK
        missing = session.exec(
            select(File)
            .where(*indexed, unseen)
            .order_by(col(File.source_key))
            .limit(MISSING_SAMPLE if blocked else missing_files)
        ).all()
        library.approved_removal_count = None
        library.pending_removal_count = proposal.absences if blocked else None
        if blocked:
            proposal.block(
                summary, [row.source_key for row in missing if row.source_key]
            )
        else:
            proposal.apply(session, missing, summary, outcome)
            source_archives.forget_absent(
                session, self.library_id, scan=self.checkpoint.epoch
            )
        self.checkpoint.completed_at = utcnow()
