"""Project exact committed print-job revisions through an engine writer."""

import json
from collections.abc import Callable, Iterable, Sequence
from datetime import datetime
from hashlib import sha256

from sqlalchemy import Float, case, cast, func, select
from sqlalchemy.engine import RowMapping
from sqlmodel import Session, col

from app.core.time import ensure_utc
from app.db.models import (
    SENTINEL_FILE_HASH,
    AnalyticsChange,
    AnalyticsFactKind,
    File,
    FileType,
    Metadata,
    PrintFailure,
    PrintJob,
    PrintTelemetrySummary,
)
from app.modules.analytics.layout import PRINT_FACT, THERMAL_COLUMNS
from app.modules.analytics.outbox import (
    PendingPrintJob,
    acknowledge_print_jobs,
    pending_print_job_query,
)
from app.modules.analytics.print_facts import (
    live_print_facts,
    projected_failure_category,
)


def project_pending_print_jobs(
    session: Session, write: Callable[[Sequence[RowMapping]], None]
) -> int:
    """The source read uses one snapshot; acknowledgements belong to the caller."""
    pending = pending_print_job_query().cte("pending")
    facts = (
        _print_fact_source()
        .where(col(PrintJob.id).in_(select(pending.c.subject_id)))
        .subquery("live_facts")
    )
    rows = (
        session.execute(
            select(
                pending.c.subject_id.label("id"),
                pending.c.revision,
                *(facts.c[key] for key in PRINT_COLUMNS[2:]),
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
        _print_fact_source()
        .add_columns(func.coalesce(col(AnalyticsChange.revision), 0).label("revision"))
        .outerjoin(
            AnalyticsChange,
            (col(AnalyticsChange.subject_id) == col(PrintJob.id))
            & (col(AnalyticsChange.fact_kind) == AnalyticsFactKind.PRINT_JOB),
        )
        .order_by(col(PrintJob.id))
        .execution_options(yield_per=4096)
    )


PRINT_COLUMNS = tuple(column.name for column in PRINT_FACT)


def _print_fact_source():
    return (
        live_print_facts()
        .add_columns(
            col(PrintJob.model_id),
            func.nullif(col(Metadata.material_type), "").label("material_type"),
            col(PrintJob.started_at),
            *(
                getattr(PrintTelemetrySummary, column.name)
                for column in THERMAL_COLUMNS
            ),
            col(PrintJob.source),
            col(PrintJob.file_id),
            case(
                (
                    (
                        (col(File.file_type) == FileType.GCODE)
                        & (col(File.sha256) != SENTINEL_FILE_HASH)
                    ),
                    col(File.id),
                ),
            ).label("gcode_revision_id"),
            col(PrintJob.batch_id),
            col(PrintJob.spool_id),
            col(PrintJob.spool_filament_id),
            col(PrintJob.requested_by),
            col(PrintJob.created_at),
            col(PrintJob.finished_at),
            (col(PrintJob.start_time_known) & col(PrintJob.finish_time_known)).label(
                "elapsed_known"
            ),
            col(PrintJob.actual_duration_s),
            col(PrintJob.filament_used_g),
            col(PrintJob.progress),
            col(PrintJob.dispatch_attempts),
            col(PrintJob.production_cost)["currency"]
            .as_string()
            .label("production_currency"),
            cast(col(PrintJob.production_cost)["material"].as_float(), Float).label(
                "production_material_cost"
            ),
            cast(col(PrintJob.production_cost)["machine"].as_float(), Float).label(
                "production_machine_cost"
            ),
            cast(col(PrintJob.production_cost)["total"].as_float(), Float).label(
                "production_total_cost"
            ),
            col(PrintJob.production_cost)["estimated"]
            .as_boolean()
            .label("production_cost_estimated"),
            col(Metadata.estimated_time_s),
            col(Metadata.filament_weight_g),
            col(Metadata.layer_height_mm),
            col(Metadata.nozzle_diameter_mm),
            col(Metadata.infill_percent),
            col(Metadata.wall_loops),
            col(Metadata.support_material),
            col(Metadata.nozzle_temperature_c),
            col(Metadata.bed_temperature_c),
            col(Metadata.slicer_name),
            col(Metadata.slicer_version),
            col(Metadata.material_brand),
            col(PrintJob.printer_name).label("recorded_printer_name"),
            cast(
                col(PrintJob.production_rates)["material_per_kg"].as_float(), Float
            ).label("production_material_per_kg"),
            col(PrintJob.production_rates)["currency"]
            .as_string()
            .label("production_rate_currency"),
            projected_failure_category(),
        )
        .outerjoin(PrintFailure, col(PrintFailure.job_id) == col(PrintJob.id))
        .outerjoin(Metadata, col(Metadata.file_id) == col(PrintJob.file_id))
        .outerjoin(
            PrintTelemetrySummary,
            col(PrintTelemetrySummary.print_job_id) == col(PrintJob.id),
        )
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
