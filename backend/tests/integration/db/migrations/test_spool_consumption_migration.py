"""Add receipts to a populated 60c4b5427194 installation without backfill."""

from pathlib import Path

import pytest
from sqlalchemy import inspect, text
from sqlmodel import Session, create_engine, select

from alembic import command
from app.core.time import utcnow
from app.db.migrate import _alembic_config, run_migrations
from app.db.models import (
    PrinterDispatchLease,
    PrintJob,
    PrintJobState,
    SpoolConsumptionReceipt,
    SystemConfig,
)
from app.db.models.production_attempts import ProductionAttempt
from app.db.url import normalize_database_url
from app.modules.printing import dispatch_leases
from tests.containers import fresh_postgres_database
from tests.factories import (
    a_gcode_artifact,
    build_print_job,
    build_printer,
    build_system_config,
)

PREVIOUS = "60c4b5427194"
REVISION = "e1580d2076ca"


class TestSpoolConsumptionMigration:
    @pytest.mark.parametrize(
        "dialect", ["sqlite", pytest.param("postgres", marks=pytest.mark.postgres)]
    )
    def test_roundtrip_preserves_existing_prints(
        self, dialect: str, tmp_path: Path
    ) -> None:
        url = (
            fresh_postgres_database("spool_consumption_upgrade")
            if dialect == "postgres"
            else f"sqlite:///{tmp_path / 'spool-consumption.sqlite'}"
        )
        config = _alembic_config(url)
        run_migrations(url)
        engine = create_engine(normalize_database_url(url))
        try:
            with Session(engine) as session:
                build_system_config(
                    session, spoolman_enabled=True, spoolman_write_force=True
                )
                job = build_print_job(
                    session,
                    a_gcode_artifact(session, "Existing completed print"),
                    printer=build_printer(session),
                    state=PrintJobState.COMPLETED,
                    spool_id=19,
                    filament_used_g=3.0,
                    filament_used_mm=1000.0,
                )
                job_id = job.id
                queued = build_print_job(
                    session,
                    a_gcode_artifact(session, "Existing queued print"),
                    printer=build_printer(session),
                    state=PrintJobState.QUEUED,
                    spool_id=19,
                )
                queued_id = queued.id
                leased_printer = build_printer(session)
                uploading = build_print_job(
                    session,
                    a_gcode_artifact(session, "Existing upload"),
                    printer=leased_printer,
                    state=PrintJobState.UPLOADING,
                )
                assert leased_printer.id is not None and uploading.id is not None
                lease_printer_id, lease_job_id = leased_printer.id, uploading.id
                assert dispatch_leases.acquire(session, lease_printer_id, lease_job_id)
                session.commit()
            for revision in (PREVIOUS, REVISION, PREVIOUS, REVISION):
                if revision == REVISION:
                    command.upgrade(config, revision)
                else:
                    command.downgrade(config, revision)
                with Session(engine) as session:
                    old_job = session.execute(
                        select(
                            PrintJob.state, PrintJob.spool_id, PrintJob.filament_used_g
                        ).where(PrintJob.id == job_id)
                    ).one()
                    assert old_job == (PrintJobState.COMPLETED, 19, 3.0)
                    assert session.execute(
                        select(PrintJob.state, PrintJob.spool_id).where(
                            PrintJob.id == queued_id
                        )
                    ).one() == (PrintJobState.QUEUED, 19)
                    assert session.execute(
                        select(SystemConfig.spoolman_write_force)
                    ).scalar_one()
                    assert (
                        session.execute(
                            select(PrinterDispatchLease.job_id).where(
                                PrinterDispatchLease.printer_id == lease_printer_id
                            )
                        ).scalar_one()
                        == lease_job_id
                    )
                    if revision != REVISION:
                        assert (
                            "spool_consumption_receipts"
                            not in inspect(engine).get_table_names()
                        )
                        previous = session.execute(
                            select(SystemConfig.spoolman_edit_version)
                        ).scalar_one()
                        session.execute(
                            text("UPDATE system_config SET spoolman_base_url=:url"),
                            {"url": f"http://fixture-{previous}.invalid"},
                        )
                        assert (
                            session.execute(
                                select(SystemConfig.spoolman_edit_version)
                            ).scalar_one()
                            == previous + 1
                        )
                        session.commit()
                    else:
                        assert session.execute(
                            select(
                                PrintJob.start_requested_at, PrintJob.start_confirmed_at
                            ).where(PrintJob.id == lease_job_id)
                        ).one() == (None, None)
                        assert (
                            session.execute(
                                select(PrintJob.spool_selection_target).where(
                                    PrintJob.id == queued_id
                                )
                            ).scalar_one()
                            is None
                        )
                        assert (
                            session.execute(
                                text("SELECT COUNT(*) FROM spool_consumption_receipts")
                            ).scalar_one()
                            == 0
                        )
                        before = session.execute(
                            select(SystemConfig.spoolman_target_version)
                        ).scalar_one()
                        session.execute(
                            text(
                                "UPDATE system_config SET spoolman_base_url='http://current.invalid'"
                            )
                        )
                        assert (
                            session.execute(
                                select(SystemConfig.spoolman_target_version)
                            ).scalar_one()
                            == before + 1
                        )
                        session.commit()
            # The current ACK path also writes physical attempts. Exercise it
            # after checking the exact Spoolman revision and upgrading fully.
            command.upgrade(config, "head")
            with Session(engine) as session:
                upgraded_upload = session.get_one(PrintJob, lease_job_id)
                requested_at = utcnow().replace(tzinfo=None)
                upgraded_upload.start_requested_at = requested_at
                session.flush()
                assert dispatch_leases.confirm_start(
                    session, lease_job_id, requested_at
                )
                session.refresh(upgraded_upload)
                assert upgraded_upload.state is PrintJobState.STARTED
                assert upgraded_upload.started_at is not None
                assert upgraded_upload.start_confirmed_at is not None
                assert requested_at <= upgraded_upload.start_confirmed_at
                attempt = session.exec(select(ProductionAttempt)).one()
                assert attempt.job_id == lease_job_id
                assert attempt.state is PrintJobState.STARTED
                assert session.exec(select(SpoolConsumptionReceipt)).all() == []
        finally:
            engine.dispose()
