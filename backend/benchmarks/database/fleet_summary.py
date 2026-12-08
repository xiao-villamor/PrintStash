"""Time the Printers page summary against a growing print history.

From ``backend``::

    python -m benchmarks.database.fleet_summary --prints 0 1000 10000 100000
    python -m benchmarks.database.fleet_summary --postgres --prints 100000

Each size gets a fresh migrated database with eight printers, a live working
set (printing, paused, queued, blocked, unassigned, operator-gated,
soft-deleted and failed jobs, material slots, tools and a maintenance window)
and *prints* terminal jobs of history. SQLite databases live under ``TMPDIR``;
``--postgres`` starts a disposable container per size.

It times what ``GET /api/v1/fleet/summary`` does after authentication: resolve
the caller's printers, build the summary and encode the response model. Every
sample opens a fresh session, as a request does, so no row comes from a warm
identity map. Like an installed vault, the database has no planner
statistics: PrintStash never runs ANALYZE, so these are the plans users get.

It prints one JSON line per size with the median, p95 and minimum, the
statement count, and a digest of the encoded response for each access scope.
Equal digests across two revisions mean byte-identical responses. Keep results
under ``reports/``.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import tempfile
from collections.abc import Mapping
from datetime import timedelta
from pathlib import Path
from statistics import median, quantiles
from time import perf_counter

# Printer credentials are encrypted with a key kept under the data root, so the
# run needs its own disposable root before the application settings load.
os.environ.setdefault(
    "VAULT_DATA_ROOT",
    tempfile.mkdtemp(prefix="fleet-summary-", dir=os.environ.get("TMPDIR")),
)

from sqlalchemy import Integer, delete, event, text  # noqa: E402
from sqlmodel import Session, SQLModel, create_engine, select  # noqa: E402

from app.core.time import utcnow  # noqa: E402
from app.db.migrate import run_migrations  # noqa: E402
from app.db.models import (  # noqa: E402
    File,
    JobPriority,
    MaterialSource,
    Model,
    OperatorGateState,
    Printer,
    PrinterMaintenanceWindow,
    PrinterStatus,
    PrintJob,
    PrintJobState,
    User,
)
from app.modules.identity import printer_rbac  # noqa: E402
from app.modules.printing import fleet  # noqa: E402
from app.schemas.fleet import FleetSummary  # noqa: E402
from tests.factories import (  # noqa: E402
    build_material_slot,
    build_print_job,
    build_printer,
    build_printer_tool,
    build_user,
    grant_printer_role,
)
from tests.factories.library_scale import build_library_at_scale  # noqa: E402
from tests.factories.print_history_scale import build_print_history_at_scale  # noqa: E402

PRINTERS = 8
HISTORY_MODELS = 2000
WARMUPS = 2

Snapshots = Mapping[int, Mapping[str, Mapping[str, object]]]


def resume_sequences(session: Session) -> None:
    """Move PostgreSQL's id sequences past the ids the scale builders wrote.

    The builders insert explicit ids in bulk, so without this the next row a
    factory adds through its sequence collides with the first of them.
    """
    if session.get_bind().dialect.name != "postgresql":
        return
    for table in SQLModel.metadata.sorted_tables:
        if "id" not in table.c or not isinstance(table.c.id.type, Integer):
            continue
        session.exec(  # type: ignore[call-overload]
            text(
                f"SELECT setval(pg_get_serial_sequence('{table.name}', 'id'), "
                f"coalesce(max(id), 1), max(id) IS NOT NULL) FROM {table.name}"
            )
        )
    session.commit()


def seed(session: Session, prints: int) -> tuple[int, int, Snapshots]:
    """Seed printers, a live working set and *prints* terminal jobs.

    Returns the admin and restricted viewer ids and a printer cache snapshot.
    """
    admin = build_user(session, superuser=True)
    viewer = build_user(session)
    statuses = (PrinterStatus.PRINTING, PrinterStatus.READY, PrinterStatus.PAUSED)
    printers = [
        build_printer(
            session,
            name=f"Bench {index}",
            status=statuses[index % 3],
            group=("Prusa", "Voron")[index % 2],
            provider_material_sync_enabled=index % 2 == 0,
        )
        for index in range(PRINTERS)
    ]
    build_library_at_scale(session, collections=40, models=HISTORY_MODELS)
    model_ids = list(session.exec(select(Model.id).order_by(Model.id)).all())
    now = utcnow()
    # The builder also writes one G-code Artifact per Model, which the working
    # set below reuses, so it always runs and an empty history is cleared after.
    build_print_history_at_scale(
        session,
        model_ids=model_ids,
        printer_ids=[printer.id for printer in printers],
        prints=max(prints, 1),
        start=now - timedelta(days=400),
        spacing=timedelta(days=399) / max(prints, 1),
    )
    if prints == 0:
        session.exec(delete(PrintJob))  # type: ignore[call-overload]
        session.commit()
    resume_sequences(session)
    artifact = session.exec(select(File).order_by(File.id)).first()
    assert artifact is not None
    for index, printer in enumerate(printers):
        if printer.status is PrinterStatus.PRINTING:
            build_print_job(
                session,
                artifact,
                printer=printer,
                state=PrintJobState.PRINTING,
                remote_filename=f"running-{index}.gcode",
                progress=0.25,
            )
        if printer.status is PrinterStatus.PAUSED:
            build_print_job(
                session, artifact, printer=printer, state=PrintJobState.PAUSED
            )
        for position, priority in enumerate(
            (JobPriority.LOW, JobPriority.RUSH, JobPriority.NORMAL)
        ):
            build_print_job(
                session,
                artifact,
                printer=printer,
                priority=priority,
                queue_position=position,
                remote_filename=f"queued-{index}-{position}.gcode",
            )
        build_material_slot(
            session, printer, slot_key="slot0", color_hex="#AA3300", label="Left"
        )
        build_material_slot(
            session,
            printer,
            slot_key="slot1",
            source=MaterialSource.MOONRAKER_SPOOLMAN,
            material_type="PETG",
        )
        build_printer_tool(session, printer, nozzle_diameter_mm=0.4 + index / 10)
    build_print_job(
        session,
        artifact,
        printer=printers[1],
        blocked_reason="material_mismatch",
        remote_filename="blocked.gcode",
    )
    build_print_job(
        session,
        artifact,
        printer=printers[2],
        state=PrintJobState.COMPLETED,
        operator_gate_state=OperatorGateState.PENDING,
    )
    build_print_job(
        session,
        artifact,
        printer=printers[5],
        state=PrintJobState.FAILED,
        operator_gate_state=OperatorGateState.PENDING,
    )
    build_print_job(session, artifact, blocked_reason="no_eligible_printer")
    build_print_job(session, artifact, state=PrintJobState.FAILED)
    build_print_job(
        session,
        artifact,
        printer=printers[3],
        state=PrintJobState.PRINTING,
        deleted_at=now,
    )
    session.add(
        PrinterMaintenanceWindow(
            printer_id=printers[4].id,
            starts_at=now - timedelta(hours=1),
            ends_at=now + timedelta(hours=1),
            reason="Belt swap",
        )
    )
    session.commit()
    for printer in printers[:3]:
        grant_printer_role(session, viewer, printer)
    snapshots = {
        printers[0].id: {
            "print_stats": {"state": "printing", "filename": "running-0.gcode"},
            "virtual_sdcard": {"progress": 0.5},
            "extruder": {"temperature": 214.5},
            "heater_bed": {"temperature": 60.0},
            "fan": {"speed": 0.8},
        }
    }
    return admin.id, viewer.id, snapshots


def route_body(session: Session, user: User, snapshots: Snapshots) -> bytes:
    """What the summary route does once the caller is authenticated."""
    printer_ids = printer_rbac.accessible_printer_ids(session, user)
    summary = FleetSummary.model_validate(
        fleet.fleet_summary(
            session,
            printer_ids,
            snapshots=snapshots,
            include_unassigned_queue=user.is_superuser,
        )
    )
    return summary.model_dump_json().encode()


def scope_digests(
    engine, admin_id: int, viewer_id: int, snapshots: Snapshots
) -> dict[str, str]:
    """Digest the encoded response for every visibility shape the reader takes."""
    bodies = {}
    with Session(engine) as session:
        for label, user_id in (("admin", admin_id), ("viewer", viewer_id)):
            user = session.get(User, user_id)
            assert user is not None
            bodies[label] = route_body(session, user, snapshots)
        every = set(session.exec(select(Printer.id)).all())
        for label, ids, unassigned in (
            ("unfiltered", None, False),
            ("no-printers-with-unassigned", set(), True),
            ("no-printers", set(), False),
            ("all-without-unassigned", every, False),
        ):
            summary = fleet.fleet_summary(
                session, ids, snapshots=snapshots, include_unassigned_queue=unassigned
            )
            bodies[label] = (
                FleetSummary.model_validate(summary).model_dump_json().encode()
            )
    return {
        label: hashlib.sha256(body).hexdigest()[:16] for label, body in bodies.items()
    }


def measure(url: str, prints: int, samples: int) -> dict[str, object]:
    run_migrations(url)
    engine = create_engine(url)
    with Session(engine) as session:
        admin_id, viewer_id, snapshots = seed(session, prints)
        history = session.exec(select(PrintJob.id)).all()
    times = []
    body = b""
    for index in range(samples + WARMUPS):
        with Session(engine) as session:
            user = session.get(User, admin_id)
            assert user is not None
            start = perf_counter()
            body = route_body(session, user, snapshots)
            elapsed = (perf_counter() - start) * 1000
        if index >= WARMUPS:
            times.append(elapsed)
    statements = 0

    def count(*_args) -> None:
        nonlocal statements
        statements += 1

    with Session(engine) as session:
        user = session.get(User, admin_id)
        assert user is not None
        event.listen(engine, "before_cursor_execute", count)
        try:
            route_body(session, user, snapshots)
        finally:
            event.remove(engine, "before_cursor_execute", count)
    result = {
        "dialect": engine.name,
        "prints": prints,
        "print_jobs_rows": len(history),
        "samples": samples,
        "median_ms": round(median(times), 2),
        "p95_ms": round(quantiles(times, n=20)[-1], 2) if samples >= 20 else None,
        "min_ms": round(min(times), 2),
        "statements": statements,
        "response_bytes": len(body),
        "digests": scope_digests(engine, admin_id, viewer_id, snapshots),
    }
    engine.dispose()
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--prints", type=int, nargs="+", default=[0, 1000, 10000, 100000]
    )
    parser.add_argument("--samples", type=int, default=21)
    parser.add_argument(
        "--postgres", action="store_true", help="use a disposable PostgreSQL container"
    )
    args = parser.parse_args()
    if args.postgres:
        from tests.containers import fresh_postgres_database, shutdown_containers

        try:
            for prints in args.prints:
                url = fresh_postgres_database(f"fleet_summary_{prints}")
                print(json.dumps(measure(url, prints, args.samples)), flush=True)
        finally:
            shutdown_containers()
        return
    for prints in args.prints:
        with tempfile.TemporaryDirectory(dir=os.environ.get("TMPDIR")) as tmp:
            url = f"sqlite:///{Path(tmp) / 'fleet.db'}"
            print(json.dumps(measure(url, prints, args.samples)), flush=True)


if __name__ == "__main__":
    main()
