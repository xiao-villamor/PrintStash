"""Reconcile a mounted folder with the catalog, in one claimed pass.

A read-only source is never written to. Its root is pinned by device and inode
for the whole scan, and absence is judged before any catalog row changes,
after matching moved files to the rows they used to be.
"""

from __future__ import annotations

import os
from collections.abc import Generator
from contextlib import closing, contextmanager
from datetime import datetime
from functools import partial
from pathlib import Path

from sqlmodel import Session

from app.core.logging import get_logger
from app.core.time import utcnow
from app.db.models import (
    ExternalLibrary,
    ExternalLibraryArchiveMode,
    ExternalLibraryCollectionMode,
    File,
    FileType,
    JobKind,
    LibrarySourceKind,
)
from app.db.session import SessionFactory, get_session_factory
from app.modules.storage.filesystem import detect_fs_kind
from app.modules.work.contracts import JobContext, JobOutcome
from app.modules.work.jobs import failure_of

from .. import archived_models, source_archives
from ..absence_guard import AbsenceVerdict
from ..root_binding import (
    ExternalRootBindingError,
    assert_root_binding,
    assert_source_root,
    expected_root_marker,
)
from .folder_homes import (
    ScanHomes,
    mounted_archive_home,
    repair_mirrored_collection_names,
)
from .indexed_files import IndexedFile, rows_of
from .indexing import reindex_changed
from .mounted_archives import index_mounted_archives, record_mounted_archives
from .mounted_changes import MountedChanges, compare_with_catalog
from .mounted_files import apply_moves, index_mounted_file, prepare_gcode_refresh
from .pinned_tree import PinnedTree, open_pinned_file, walk_pinned
from .progress import ReadingProgress
from .remote_scan import scan_remote_library
from .retirement import report_archives
from .scan_claim import (
    RemovalJudgement,
    ScanClaim,
    claim_scan,
    coalesce,
    refuse_unusable_root,
    source_root_error,
)
from .schedule import request_scan
from .source_markers import SourceMarkers, is_current
from .summary import ScanSummary

logger = get_logger(__name__)


class ScanRefused(Exception):
    """The scan stops as an error; ``None`` keeps the one its summary holds."""

    def __init__(self, error: str | None) -> None:
        super().__init__(error)
        self.error = error


class RemovalsBlocked(ScanRefused):
    """The absence guard refused what the scan would remove."""

    def __init__(self, pending: int) -> None:
        super().__init__(None)
        self.pending = pending


def scan_library(
    library_id: int,
    *,
    relative_path: str | None = None,
    job_context: JobContext | None = None,
    session_factory: SessionFactory | None = None,
) -> dict[str, object]:
    """Reconcile a library's index with its source. Returns the summary.

    A remote source is scanned by :func:`scan_remote_library`. Everything past
    the claim runs under a blanket guard, because a failure outside a file's
    own boundary (a share dropping mid-walk) must still settle the library.
    """
    factory = session_factory or get_session_factory()
    with factory.scoped_session() as session:
        library = session.get(ExternalLibrary, library_id)
        remote = (
            library is not None and library.source_kind != LibrarySourceKind.MOUNTED
        )
        if remote:
            return scan_remote_library(
                library_id, job_context=job_context, session_factory=factory
            )
    with factory.scoped_session() as session:
        library = session.get(ExternalLibrary, library_id)
        if library is None:
            raise ValueError(f"external library {library_id} not found")
        refused = refuse_unusable_root(session, library, job_context)
        if refused is not None:
            return refused
        claim = claim_scan(session, library_id, job_context, session_factory=factory)
        if claim is None:
            return coalesce(session, library_id, job_context)
        summary = ScanSummary()
        try:
            return _run_claimed(claim, relative_path, summary)
        except Exception as exc:  # noqa: BLE001 — never leave the row RUNNING
            logger.exception("scan[lib=%s] crashed", library_id)
            return claim.abort(summary, f"scan_failed: {exc}")


def _run_claimed(
    claim: ScanClaim, relative_path: str | None, summary: ScanSummary
) -> dict[str, object]:
    """Reconcile under *claim*, and settle it whether or not the scan refused."""
    try:
        root = _usable_root(claim)
        scope = _scope_of(root, relative_path)
        try:
            files = _reconcile(claim, root, scope, summary)
        except RemovalsBlocked as blocked:
            return _propose_removals(
                claim, summary, blocked.pending, scoped=bool(scope)
            )
    except ScanRefused as refused:
        return claim.abort(summary, refused.error)
    claim.finish(summary, judgement=None if scope else RemovalJudgement(None))
    logger.info(
        "scan[lib=%s] done added=%d updated=%d moved=%d removed=%d "
        "skipped=%d errors=%d",
        claim.library_id,
        summary.added,
        summary.updated,
        summary.moved,
        summary.removed,
        summary.skipped,
        len(summary.errors),
    )
    if claim.job_context is not None:
        _complete_job(claim.job_context, summary, files)
    return summary.as_dict()


def _propose_removals(
    claim: ScanClaim, summary: ScanSummary, pending: int, *, scoped: bool
) -> dict[str, object]:
    """Settle a blocked scan with what it proposes to remove.

    A folder cannot judge its whole source, so a blocked folder scan asks for
    a full one, which decides and asks for approval if it must.
    """
    if not scoped:
        return claim.abort(summary, None, judgement=RemovalJudgement(pending))
    result = claim.abort(summary, None)
    request_scan(claim.session, claim.library_id)
    from app.modules.work import nudge

    nudge(JobKind.SOURCES_SCAN)
    return result


def _complete_job(job_context: JobContext, summary: ScanSummary, files: int) -> None:
    """Complete the scan's Job, naming the files that failed.

    The Job itself completed even with per-file errors; the PARTIAL signal
    lives on the library status and in the result's errors.
    """
    job_context.finish(
        JobOutcome.COMPLETED,
        result=summary.as_dict(),
        processed=files,
        total=files,
        succeeded=summary.added + summary.updated,
        skipped=summary.skipped,
        failed=len(summary.errors),
        retryable=bool(summary.errors),
        failed_items=[
            {
                "name": item.split(":", 1)[0],
                "reason": item.split(":", 1)[-1],
                "retryable": True,
            }
            for item in summary.errors
        ],
    )


def _scope_of(root: Path, relative_path: str | None) -> tuple[str, ...]:
    """The folder below *root* a scan is limited to; empty for all of it."""
    if not relative_path:
        return ()
    candidate = (root / relative_path).resolve()
    if candidate != root and root not in candidate.parents:
        raise ValueError("path_outside_library_root")
    if not candidate.is_dir() or not os.access(candidate, os.R_OK):
        raise ValueError("path_missing_or_unreadable")
    return candidate.relative_to(root).parts


@contextmanager
def _refusing_another_root() -> Generator[None]:
    """Stop the scan when the root is no longer the one it started with."""
    try:
        yield
    except ExternalRootBindingError as exc:
        raise ScanRefused(failure_of(exc)) from exc


def _assert_same_root(library: ExternalLibrary, root: Path, tree: PinnedTree) -> None:
    """Refuse a listing whose root was replaced since it was walked."""
    tree.assert_root_unchanged(root)
    if library.writeback_enabled:
        assert_root_binding(library)


def _usable_root(claim: ScanClaim) -> Path:
    """The claimed library's root, checked again and its filesystem noted.

    A mount may be replaced between the first probe and the claim. The
    filesystem class tells the UI and the watcher whether real-time watching
    can work for this root.
    """
    library = claim.library
    root = Path(library.root_path).expanduser().resolve(strict=False)
    try:
        assert_source_root(library)
    except ExternalRootBindingError as exc:
        logger.warning(
            "scan[lib=%s] aborted: root %s not usable", claim.library_id, root
        )
        raise ScanRefused(source_root_error(library, exc)) from exc
    library.fs_kind = detect_fs_kind(root)
    claim.session.add(library)
    claim.session.commit()
    return root


def _reconcile(
    claim: ScanClaim, root: Path, scope: tuple[str, ...], summary: ScanSummary
) -> int:
    """Bring the catalog in line with the folder. Returns how many files it lists.

    The root is checked after the walk, before the listing becomes catalog
    truth, and after the reads, before the listing is applied as absence.
    """
    session, library, library_id = claim.session, claim.library, claim.library_id
    with _refusing_another_root():
        tree = walk_pinned(
            root,
            scope,
            expected_marker=expected_root_marker(library)
            if library.writeback_enabled
            else None,
            archives=library.archive_mode != ExternalLibraryArchiveMode.IGNORE,
        )
    with closing(tree):
        with _refusing_another_root():
            _assert_same_root(library, root, tree)
        indexing = library.archive_mode == ExternalLibraryArchiveMode.INDEX
        changes = compare_with_catalog(
            session, library_id, root, scope, tree, indexing=indexing
        )
        approved = None if scope else library.approved_removal_count
        if changes.proposal.verdict(approved=approved) is AbsenceVerdict.BLOCK:
            changes.proposal.block(
                summary, [row.source_key or row.path for row in changes.missing]
            )
            logger.warning(
                "scan[lib=%s] blocked: %d of %d indexed files absent",
                library_id,
                len(changes.missing),
                len(changes.indexed),
            )
            raise RemovalsBlocked(changes.proposal.absences)
        outcome = _apply_present(claim, root, tree, changes, summary, indexing)
        with _refusing_another_root():
            _assert_same_root(library, root, tree)
        source_archives.forget_absent(
            session,
            library_id,
            present={entry.key for entry in tree.archives.values()},
            scope="/".join(scope) if scope else None,
        )
        if library.collection_mode == ExternalLibraryCollectionMode.MIRROR:
            repair_mirrored_collection_names(
                session, library_id, tree.files, changes.indexed
            )
        changes.proposal.apply(
            session, library_id, rows_of(session, changes.missing), summary, outcome
        )
        report_archives(session, library_id, summary, outcome, indexing=indexing)
        return len(tree.files)


def _apply_present(
    claim: ScanClaim,
    root: Path,
    tree: PinnedTree,
    changes: MountedChanges,
    summary: ScanSummary,
    indexing: bool,
) -> archived_models.ArchiveOutcome:
    """Apply everything the listing holds: moves, then files, then archives."""
    session, library = claim.session, claim.library
    apply_moves(session, library, tree, changes.moves, changes.indexed, summary)
    homes = ScanHomes()
    archive_home = mounted_archive_home(session, library, homes)
    summary.archives = record_mounted_archives(
        session, library, tree, scan=claim.token, home=archive_home
    )
    placement = archived_models.ArchivePlacement(
        uri=lambda key: str(root / key),
        home=archive_home,
        tombstoned=lambda key: key in changes.tombstones,
    )
    outcome = archived_models.ArchiveOutcome()
    for new_key, old_key in changes.archive_moves.origins.items():
        outcome.moved += archived_models.move_archive(
            session,
            library,
            old_key,
            new_key,
            changes.vanished_archives[old_key],
            placement,
        )
    _index_files(claim, tree, changes, homes, summary)
    if indexing:
        index_mounted_archives(
            session,
            library,
            tree,
            changes.archive_moves.readings,
            placement,
            outcome,
            summary,
        )
    return outcome


def _row_to_read(
    session: Session, recorded: IndexedFile, listed: SourceMarkers, now: datetime
) -> File | None:
    """The row whose bytes must be read again, or ``None`` to leave it as it is.

    The record decides for a file that did not change. A file that did is judged
    again by its row as it is now, which may have been purged since.
    """
    if is_current(recorded, listed, now):
        return None
    row = session.get(File, recorded.id)
    return None if row is None or is_current(row, listed, now) else row


def _index_files(
    claim: ScanClaim,
    tree: PinnedTree,
    changes: MountedChanges,
    homes: ScanHomes,
    summary: ScanSummary,
) -> None:
    """Index the new files and re-read the changed ones, each on its own.

    A failed flush leaves the transaction unusable, so a file that fails rolls
    it back: without that every later file would fail too (#633).
    """
    session, library = claim.session, claim.library
    progress = ReadingProgress(claim.job_context, len(tree.files))
    now = utcnow()
    for index, (path, entry) in enumerate(tree.files.items(), start=1):
        progress.reading(index, entry.name)
        if path in changes.moves.files:
            continue
        recorded = changes.indexed.get(path)
        try:
            if recorded is None and entry.key in changes.tombstones:
                summary.skipped += 1
                continue
            existing = None
            if recorded is not None:
                listed = SourceMarkers(entry.size, entry.mtime)
                existing = _row_to_read(session, recorded, listed, now)
                if existing is None:
                    summary.skipped += 1
                    continue
            fresh = existing is None or existing.file_type == FileType.GCODE
            with open_pinned_file(tree, entry, fresh=fresh) as read_path:
                if existing is None:
                    index_mounted_file(
                        session,
                        library,
                        entry,
                        session_factory=claim.session_factory,
                        tree=tree,
                        read_path=read_path,
                        homes=homes,
                        blob_hash=changes.moves.hashes.get(path),
                    )
                    summary.added += 1
                elif reindex_changed(
                    session,
                    existing,
                    read_path,
                    entry.size,
                    entry.mtime,
                    prepare=partial(
                        prepare_gcode_refresh, session, tree, entry, existing
                    )
                    if existing.file_type == FileType.GCODE
                    else None,
                ):
                    summary.updated += 1
                else:
                    summary.skipped += 1
        except Exception as exc:  # noqa: BLE001 — per-file boundary
            session.rollback()
            homes.forget()
            logger.exception("scan[lib=%s] failed on %s", claim.library_id, path)
            summary.errors.append(f"{path}: {exc}")
