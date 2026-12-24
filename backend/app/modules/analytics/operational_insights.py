"""Direct observations of an idle printer or a spool with insufficient stock."""

from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timedelta
from math import isfinite
from pathlib import Path
from typing import Annotated, Literal

from pydantic import BaseModel, Field, TypeAdapter, ValidationError
from sqlalchemy import func
from sqlmodel import Session, col, select

from app.core.time import ensure_utc, utcnow
from app.db.models import (
    ArtifactMaterialRequirement,
    File,
    InsightKind,
    Metadata,
    Model,
    Printer,
    PrinterMaintenanceWindow,
    PrintJob,
    PrintJobState,
)
from app.db.scopes import live
from app.modules.administration.runtime_config import spoolman_enabled
from app.modules.analytics.insight_catalog import (
    FLEET_IDLE_SECONDS,
    FLEET_QUEUE_WAIT_MINUTES,
    SPOOL_JOB_LIMIT,
)
from app.modules.analytics.telemetry import TelemetryPrinterState
from app.modules.derivatives.sliced_reads import plate_metadata
from app.modules.media.sliced_gcode import is_container
from app.modules.printing.spoolman import SpoolmanError, get_spoolman_client
from app.modules.work.async_steps import run_async


class IdlePrinterEvidence(BaseModel):
    kind: Literal[InsightKind.FLEET_IMBALANCE] = InsightKind.FLEET_IMBALANCE
    queued: int = Field(gt=0)
    observed_idle_seconds: int = Field(ge=FLEET_IDLE_SECONDS)


class SpoolShortageEvidence(BaseModel):
    kind: Literal[InsightKind.SPOOL_SHORTAGE] = InsightKind.SPOOL_SHORTAGE
    spool_id: int = Field(gt=0)
    queued: int = Field(gt=0)
    required_grams: float = Field(gt=0, allow_inf_nan=False)
    remaining_grams: float = Field(ge=0, allow_inf_nan=False)


type OperationalEvidence = Annotated[
    IdlePrinterEvidence | SpoolShortageEvidence, Field(discriminator="kind")
]
OPERATIONAL_EVIDENCE: TypeAdapter[OperationalEvidence] = TypeAdapter(
    OperationalEvidence
)


@dataclass(frozen=True)
class OperationalFinding:
    printer_id: int | None
    subject: str
    evidence: OperationalEvidence


@dataclass(frozen=True)
class OperationalEvaluation:
    evaluated: frozenset[InsightKind]
    findings: list[OperationalFinding]


def evaluate_operations(session: Session, path: Path) -> OperationalEvaluation:
    now = utcnow()
    findings = _idle_printers(session, path, now)
    kinds = {InsightKind.FLEET_IMBALANCE}
    shortages = _spool_shortages(session)
    if shortages is not None:
        kinds.add(InsightKind.SPOOL_SHORTAGE)
        findings.extend(shortages)
    return OperationalEvaluation(frozenset(kinds), findings)


def _idle_printers(
    session: Session, path: Path, now: datetime
) -> list[OperationalFinding]:
    from app.modules.analytics.duckdb_projection import connect
    from app.modules.analytics.duckdb_state_intervals import (
        StateIntervalRange,
        read_fleet_state_intervals,
    )

    queued = session.exec(
        select(PrintJob.printer_id, PrintJob.target_group, func.count())
        .where(
            PrintJob.state == PrintJobState.QUEUED,
            PrintJob.created_at < now - timedelta(minutes=FLEET_QUEUE_WAIT_MINUTES),
            col(PrintJob.dispatch_claimed_at).is_(None),
            live(PrintJob),
        )
        .group_by(col(PrintJob.printer_id), col(PrintJob.target_group))
    ).all()
    if not queued:
        return []
    in_maintenance = select(PrinterMaintenanceWindow.printer_id).where(
        live(PrinterMaintenanceWindow),
        PrinterMaintenanceWindow.starts_at <= now,
        PrinterMaintenanceWindow.ends_at > now,
    )
    counts = {}
    for id_, group in session.exec(
        select(Printer.id, Printer.group).where(
            live(Printer),
            col(Printer.id).not_in(in_maintenance),
            col(Printer.drain_mode).is_(False),
        )
    ):
        assert id_ is not None
        count = sum(
            n
            for assigned, target, n in queued
            if assigned == id_
            or (assigned is None and (target is None or group == target))
        )
        if count:
            counts[id_] = count
    if not counts:
        return []
    # A couple of seconds for the projection transaction to publish the most
    # recent sample. Gaps in the required interval are explicit and fail closed.
    end = ensure_utc(now) - timedelta(seconds=5)
    period = StateIntervalRange(end - timedelta(seconds=FLEET_IDLE_SECONDS), end)
    with connect(path) as engine:
        spans = read_fleet_state_intervals(engine, tuple(counts), period)
    return [
        OperationalFinding(
            span.printer_id,
            str(span.printer_id),
            IdlePrinterEvidence(
                queued=counts[span.printer_id],
                observed_idle_seconds=FLEET_IDLE_SECONDS,
            ),
        )
        for span in spans
        if span.state is TelemetryPrinterState.IDLE
        and span.starts_at == period.start_at
        and span.ends_at == period.end_at
    ]


class _InventoryRow(BaseModel):
    id: int = Field(gt=0)
    remaining_weight: float | None = Field(default=None, ge=0, allow_inf_nan=False)


def _spool_shortages(session: Session) -> list[OperationalFinding] | None:
    if not spoolman_enabled(session):
        return []
    rows = session.exec(
        select(
            PrintJob.spool_id, PrintJob.plate_index, File, Metadata.filament_weight_g
        )
        .join(File, col(File.id) == col(PrintJob.file_id))
        .join(Model, col(Model.id) == col(PrintJob.model_id))
        .outerjoin(Metadata, col(Metadata.file_id) == col(File.id))
        .where(
            PrintJob.state == PrintJobState.QUEUED,
            col(PrintJob.spool_id).is_not(None),
            live(PrintJob),
            live(File),
            live(Model),
        )
        .limit(SPOOL_JOB_LIMIT + 1)
    ).all()
    if len(rows) > SPOOL_JOB_LIMIT:
        return None
    if not rows:
        return []
    file_ids = {file.id for _, _, file, _ in rows}
    multi = set(
        session.exec(
            select(ArtifactMaterialRequirement.file_id)
            .where(col(ArtifactMaterialRequirement.file_id).in_(file_ids))
            .group_by(col(ArtifactMaterialRequirement.file_id))
            .having(func.count() > 1)
        )
    )
    by_spool = defaultdict(list)
    plates = {}
    for spool_id, plate, file, grams in rows:
        assert spool_id is not None
        if file.id in multi:
            grams = None
        elif is_container(file):
            if file.id not in plates:
                plates[file.id] = {
                    entry.number: entry.metadata.filament_weight_g
                    for entry in plate_metadata(session, file)
                }
            grams = plates[file.id].get(plate)
        by_spool[spool_id].append(grams)
    try:
        client = get_spoolman_client(session)
        inventory = run_async(client.list_spools(include_archived=False))
    except SpoolmanError:
        return None
    result = []
    for record in inventory:
        try:
            spool = _InventoryRow.model_validate(record)
        except ValidationError:
            continue
        estimates = by_spool.get(spool.id)
        if not estimates or spool.remaining_weight is None:
            continue
        known = [g for g in estimates if g is not None and isfinite(g) and g > 0]
        if len(known) != len(estimates):
            continue
        required = sum(known)
        if required > spool.remaining_weight:
            result.append(
                OperationalFinding(
                    None,
                    str(spool.id),
                    SpoolShortageEvidence(
                        spool_id=spool.id,
                        queued=len(estimates),
                        required_grams=required,
                        remaining_grams=spool.remaining_weight,
                    ),
                )
            )
    return result
