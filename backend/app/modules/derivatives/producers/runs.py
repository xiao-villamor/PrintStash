"""One producer run: what it claims, how it fails, and who hears about it."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from sqlmodel import Session, select

from app.core.time import utcnow
from app.db.models import (
    DerivativeKind,
    DerivativeState,
    File,
    JobKind,
    SystemConfig,
)
from app.db.scopes import live
from app.db.session import get_session_factory
from app.modules.media.mesh_contracts import MeshMeasurements
from app.modules.media.sliced_archive import SlicedGeometry
from app.modules.work.contracts import JobExecution

from .. import policy, records
from .facts import apply_measurements, metadata_row


class ArtifactGone(Exception):
    """The Artifact was trashed or deleted; there is nothing to derive."""


@dataclass
class Outcome:
    """What one producer run did, per kind, for the Job's result."""

    kinds: dict[DerivativeKind, DerivativeState]

    def as_result(self) -> dict[str, Any]:
        return {"derivatives": dict(sorted(self.kinds.items()))}


def announce(file_row: File, outcome: Outcome) -> Outcome:
    """Tell viewers of the Model that its Artifact's derivatives changed."""
    from app.modules.work import events

    assert file_row.id is not None
    for kind, state in outcome.kinds.items():
        events.derivative_changed(
            model_id=file_row.model_id, file_id=file_row.id, kind=kind, state=state
        )
    return outcome


def _live_file(session: Session, file_id: int) -> File:
    file_row = session.exec(select(File).where(File.id == file_id, live(File))).first()
    if file_row is None:
        raise ArtifactGone(str(file_id))
    return file_row


def begin(
    file_id: int,
    definition: JobKind,
    *,
    execution: JobExecution | None = None,
    claimed: Callable[
        [Session, File, dict[DerivativeKind, records.DerivativeAttempt], SystemConfig],
        None,
    ]
    | None = None,
) -> tuple[File, dict[DerivativeKind, records.DerivativeAttempt]] | None:
    """Claim the kinds this Artifact still needs, in one transaction.

    ``claimed`` runs in that transaction once the claims are made, for work
    that needs the same locks: it shares the commit instead of taking the
    writer a second time. What the caller reads is loaded in it too: a refresh
    after the commit would be a second transaction.
    """
    now = utcnow()
    with get_session_factory().scoped_session() as session:
        if execution is not None:
            records.require_execution(session, execution)
        config = policy.lock_enabled(session, definition)
        try:
            file_row = _live_file(session, file_id)
        except ArtifactGone:
            return None
        attempts = records.begin_group(
            session, file_row, definition, now=now, execution=execution
        )
        if claimed is not None:
            claimed(session, file_row, attempts, config)
        session.flush()
        session.refresh(file_row)
        session.expunge(file_row)
        session.commit()
    return file_row, attempts


def fail(
    attempt: records.DerivativeAttempt,
    reason: str,
    *,
    deterministic: bool,
    duration_ms: int | None = None,
    peak_rss_bytes: int | None = None,
    withdraw_geometry: bool = False,
) -> None:
    """Record why a claimed kind failed.

    ``withdraw_geometry`` also withdraws the facts of the previous parser, in
    the transaction that proves this attempt is still the current one.
    """
    with get_session_factory().scoped_session() as session:
        records.mark_failed(
            session,
            attempt,
            reason,
            now=utcnow(),
            deterministic=deterministic,
            duration_ms=duration_ms,
            peak_rss_bytes=peak_rss_bytes,
        )
        if withdraw_geometry:
            meta = metadata_row(session, attempt.file_id)
            apply_measurements(meta, MeshMeasurements.unavailable())
            session.add(meta)
        session.commit()


def skip_meshless(attempt: records.DerivativeAttempt) -> DerivativeState:
    """Settle a kind that needs a mesh the archive does not hold."""
    with get_session_factory().scoped_session() as session:
        records.mark_skipped(
            session, attempt, SlicedGeometry.GCODE_ONLY.value, now=utcnow()
        )
        session.commit()
    return DerivativeState.SKIPPED


def announced(produce):
    """Tell viewers what a producer settled, once it returns.

    A newer intent may own the row by then. The scoped session has rolled back
    all output SQL, retaining durable byte receipts for reconciliation.
    """

    def run(file_id: int, *, execution: JobExecution | None = None) -> Outcome:
        try:
            outcome = produce(file_id, execution=execution)
        except records.AttemptSuperseded:
            return Outcome({})
        if outcome.kinds:
            with get_session_factory().scoped_session() as session:
                file_row = session.get(File, file_id)
                if file_row is not None:
                    session.expunge(file_row)
            if file_row is not None:
                announce(file_row, outcome)
        return outcome

    run.__doc__ = produce.__doc__
    return run
