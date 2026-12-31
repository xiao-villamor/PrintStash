"""Shared Statistics data and time window for PRI-64 parity."""

from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlmodel import Session

from app.core.telemetry_sampling import TelemetryInterval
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
    session: Session, job: PrintJob, **readings: float | None
) -> PrintTelemetrySummary:
    return save(
        session,
        PrintTelemetrySummary(
            print_job_id=job.id,
            samples=4,
            missed_samples=1,
            nozzle_peak_c=220,
            **readings,
        ),
    )


def build_insight_projection(path, kind, sample_case: str, *, end: datetime) -> None:
    """Produce comparable target and reference prints in a disposable DuckDB snapshot."""
    from app.core.time import ensure_utc
    from app.db.models import InsightKind
    from app.modules.analytics.duckdb_projection import _ensure_table, connect
    from app.modules.analytics.telemetry import (
        TelemetryPrinterState,
        TelemetrySample,
        append_duckdb,
    )

    end = ensure_utc(end).replace(tzinfo=None)
    size = 8 if sample_case == "small" else 40
    with_effect = sample_case != "null"
    jobs = []
    telemetry = []
    for i in range(size * 2):
        target = i < size
        flagged = target and with_effect
        printer = 1 if target else 2
        model = 1
        when = end - timedelta(days=1)
        state = "failed" if flagged else "completed"
        chamber = None
        used = 50
        actual = 1000
        cost = 2.0
        if kind is InsightKind.TEMPERATURE_FAILURE:
            printer = 1
            chamber = 25 if target else 35
        elif kind is InsightKind.THERMAL_INSTABILITY:
            printer = 1
            state = "failed" if target else "completed"
            for k in range(12):
                delta = (k % 2 - 0.5) * 12 if flagged else 0
                telemetry.append(
                    TelemetrySample(
                        printer,
                        when - timedelta(seconds=5 * (k + 1), hours=i),
                        TelemetryPrinterState.PRINTING,
                        i + 1,
                        200 + delta,
                        None,
                        None,
                        None,
                        None,
                        None,
                        200,
                        None,
                    )
                )
            when -= timedelta(hours=i)
        elif kind is InsightKind.FILAMENT_DRIFT:
            state = "completed"
            used = 70 if flagged else 50
        elif kind is InsightKind.MAINTENANCE_DRIFT:
            printer = 1
            # The first observations are early in the maintenance cycle.
            when = end - timedelta(hours=(size * 2 - i) * 10)
            actual = 36_000
            state = "failed" if i >= size and with_effect else "completed"
        elif kind in (
            InsightKind.PRINTER_DEGRADATION,
            InsightKind.FILAMENT_WASTE,
            InsightKind.COST_DRIFT,
        ):
            printer = 1
            when -= timedelta(days=0 if target else 30)
            if kind is InsightKind.COST_DRIFT:
                state = "completed"
                cost = 3.0 if flagged else 2.0
        jobs.append(
            (i + 1, printer, model, when, when, state, chamber, used, actual, cost)
        )
    with connect(path) as engine:
        _ensure_table(engine, "print_job")
        engine.execute("""
            CREATE TABLE analytics_maintenance_event (
                id BIGINT, printer_id BIGINT, present BOOLEAN, performed_at TIMESTAMP, category VARCHAR
            )
        """)
        engine.execute(
            "INSERT INTO analytics_maintenance_event VALUES (1, 1, true, ?, 'nozzle')",
            [end - timedelta(days=40)],
        )
        engine.executemany(
            """
            INSERT INTO print_job (id, revision, printer_id, model_id, occurred_at, finished_at, state, chamber_mean_c,
                                   filament_used_g, actual_duration_s, production_total_cost, material_type,
                                   filament_weight_g, estimated_time_s, production_material_per_kg,
                                   production_machine_cost, production_currency, production_rate_currency, production_cost_estimated)
            VALUES (?, 1, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'PLA', 50, 1000, 20, 1, 'EUR', 'EUR', false)
        """,
            jobs,
        )
    if telemetry:
        append_duckdb(path, telemetry, None, interval=TelemetryInterval.SECONDS_5)
