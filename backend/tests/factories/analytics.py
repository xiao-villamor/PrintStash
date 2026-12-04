"""Shared Statistics data and time window for PRI-64 parity."""

from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlmodel import Session

from app.db.models import (
    SENTINEL_FILE_HASH,
    SENTINEL_MODEL_HASH,
    Collection,
    CollectionPermission,
    FilamentProfile,
    File,
    FileType,
    Model,
    Printer,
    PrintJob,
    PrintJobState,
    PrintTelemetrySummary,
    User,
)
from app.schemas.production_costing import JobProductionCost
from tests.factories._support import save
from tests.factories.identity import build_user, grant_collection_role
from tests.factories.library import build_collection, build_file, build_model
from tests.factories.ops import build_filament_profile
from tests.factories.printers import build_print_job, build_printer

STATISTICS_NOW = datetime(2026, 6, 15, 12)


@dataclass
class StatisticsVault:
    printer: Printer
    model: Model
    artifact: File
    visible: Collection
    restricted: Collection
    viewer: User
    grant: CollectionPermission
    profile: FilamentProfile
    manual: PrintJob
    external: PrintJob
    cancelled: PrintJob
    failed: PrintJob


def build_statistics_vault(session: Session) -> StatisticsVault:
    visible = build_collection(session, "Visible")
    restricted = build_collection(session, "Restricted")
    viewer = build_user(session, superuser=False)
    grant = grant_collection_role(session, viewer, visible)
    printer = build_printer(session, name="Workshop")
    profile = build_filament_profile(session, spoolman_filament_id=17)
    model = build_model(session, collection=visible)
    artifact = build_file(
        session,
        model,
        file_type=FileType.GCODE,
        recommended=True,
        metadata={"material_type": "PLA", "estimated_time_s": 180, "wall_loops": 2},
    )
    manual = build_print_job(
        session,
        artifact,
        printer=printer,
        state=PrintJobState.COMPLETED,
        created_at=STATISTICS_NOW - timedelta(days=1),
        cost=0,
        filament_g_effective=0,
        production_cost=JobProductionCost(
            currency="USD", material=None, machine=None, total=0.0, estimated=False
        ).model_dump(),
        requested_by=viewer.id,
        spool_id=7,
        spool_name="Sample roll",
        spool_filament_id=17,
    )
    external_model = build_model(session, hash=SENTINEL_MODEL_HASH)
    external_file = build_file(session, external_model, sha256=SENTINEL_FILE_HASH)
    external = build_print_job(
        session,
        external_file,
        printer=printer,
        state=PrintJobState.COMPLETED,
        finished_at=STATISTICS_NOW - timedelta(days=32),
        source="external",
    )
    cancelled = build_print_job(
        session,
        artifact,
        printer=printer,
        state=PrintJobState.CANCELLED,
        finished_at=STATISTICS_NOW - timedelta(days=200),
    )
    failed = build_print_job(
        session,
        artifact,
        printer=printer,
        state=PrintJobState.FAILED,
        finished_at=STATISTICS_NOW - timedelta(days=400),
    )
    return StatisticsVault(
        printer,
        model,
        artifact,
        visible,
        restricted,
        viewer,
        grant,
        profile,
        manual,
        external,
        cancelled,
        failed,
    )


def build_print_telemetry_summary(
    session: Session, job: PrintJob
) -> PrintTelemetrySummary:
    return save(
        session,
        PrintTelemetrySummary(
            print_job_id=job.id, samples=4, missed_samples=1, nozzle_peak_c=220
        ),
    )
