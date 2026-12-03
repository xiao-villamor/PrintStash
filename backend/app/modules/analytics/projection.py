"""Project exact committed print-job revisions through an engine writer."""

import json
from collections.abc import Callable, Iterable, Sequence
from datetime import datetime
from hashlib import sha256

from sqlalchemy import func, select
from sqlalchemy.engine import RowMapping
from sqlmodel import Session, col

from app.core.time import ensure_utc
from app.db.models import AnalyticsChange, AnalyticsFactKind, PrintJob
from app.modules.analytics.outbox import (
    PendingPrintJob,
    acknowledge_print_jobs,
    pending_print_job_query,
)
from app.modules.analytics.print_facts import live_terminal_prints


def project_pending_print_jobs(
    session: Session, write: Callable[[Sequence[RowMapping]], None]
) -> int:
    """The source read uses one snapshot; acknowledgements belong to the caller."""
    pending = pending_print_job_query().cte("pending")
    facts = (
        live_terminal_prints()
        .where(col(PrintJob.id).in_(select(pending.c.subject_id)))
        .subquery("live_facts")
    )
    rows = (
        session.execute(
            select(
                pending.c.subject_id.label("id"),
                pending.c.revision,
                facts.c.printer_id,
                facts.c.printer_name,
                facts.c.occurred_at,
                facts.c.state,
                facts.c.filament_g,
                facts.c.cost,
            )
            .select_from(pending)
            .outerjoin(facts, facts.c.id == pending.c.subject_id)
        )
        .mappings()
        .all()
    )
    if not rows:
        return 0
    write(rows)
    acknowledge_print_jobs(
        session, [PendingPrintJob(row["id"], row["revision"]) for row in rows]
    )
    return len(rows)


def print_job_snapshot():
    """Stream source facts and the revision visible in the same SQL snapshot."""
    return (
        live_terminal_prints()
        .add_columns(func.coalesce(col(AnalyticsChange.revision), 0).label("revision"))
        .outerjoin(
            AnalyticsChange,
            (col(AnalyticsChange.subject_id) == col(PrintJob.id))
            & (col(AnalyticsChange.fact_kind) == AnalyticsFactKind.PRINT_JOB),
        )
        .order_by(col(PrintJob.id))
        .execution_options(yield_per=4096)
    )


PRINT_COLUMNS = (
    "id",
    "revision",
    "printer_id",
    "printer_name",
    "occurred_at",
    "state",
    "filament_g",
    "cost",
)


def source_proof(session: Session) -> "SnapshotProof":
    proof = SnapshotProof()
    with session.execute(print_job_snapshot()) as rows:
        proof.add(tuple(row[key] for key in PRINT_COLUMNS) for row in rows.mappings())
    return proof


class SnapshotProof:
    def __init__(self) -> None:
        self.count = 0
        self._hash = sha256()

    def add(self, rows: Iterable[Sequence]) -> None:
        for row in rows:
            normalized = [
                ensure_utc(value).isoformat() if isinstance(value, datetime) else value
                for value in row
            ]
            self._hash.update(
                json.dumps(normalized, allow_nan=False, separators=(",", ":")).encode()
            )
            self._hash.update(b"\n")
            self.count += 1

    def covers(self, other: "SnapshotProof") -> bool:
        return self.count == other.count and self._hash.digest() == other._hash.digest()
