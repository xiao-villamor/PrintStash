"""Upgrade a populated production-attempt schema without changing prior evidence."""

from pathlib import Path

import pytest
from sqlalchemy import MetaData, Table
from sqlmodel import Session, create_engine, select

from alembic import command
from app.core.time import utcnow
from app.db.migrate import _alembic_config, run_migrations
from app.db.models import (
    PrintJob,
    PrintJobState,
    SpoolConsumptionReceipt,
    SpoolReservationAttempt,
    StockAttemptState,
)
from app.db.models.spool_consumption import SpoolConsumptionState
from app.db.url import normalize_database_url
from app.modules.printing import print_spools, spool_reservations, spoolman_editing
from tests.containers import fresh_postgres_database
from tests.factories import (
    a_gcode_artifact,
    build_print_job,
    build_printer,
    build_system_config,
    build_user,
)
from tests.factories.migration_rows import orm_writable
from tests.factories.ops import build_spool_consumption_receipt

PREVIOUS = "cc29cf6481bd"
REVISION = "ee8964733411"


class TestSpoolReservationUpgrade:
    @pytest.mark.parametrize(
        "dialect", ["sqlite", pytest.param("postgres", marks=pytest.mark.postgres)]
    )
    def test_preserves_prior_inventory_evidence(
        self, dialect: str, tmp_path: Path
    ) -> None:
        url = (
            fresh_postgres_database("stock_upgrade")
            if dialect == "postgres"
            else f"sqlite:///{tmp_path / 'stock.sqlite'}"
        )
        config = _alembic_config(url)
        if dialect == "postgres":
            run_migrations(url)
            command.downgrade(config, PREVIOUS)
        else:
            command.upgrade(config, PREVIOUS)
        engine = create_engine(normalize_database_url(url))
        try:
            with orm_writable(engine), Session(engine) as session:
                user = build_user(session, superuser=True)
                system = build_system_config(
                    session,
                    spoolman_enabled=True,
                    spoolman_base_url="http://stock.test",
                )
                artifact = a_gcode_artifact(session, "Existing stock plan")
                printer = build_printer(session)
                active = build_print_job(
                    session, artifact, printer=printer, state=PrintJobState.PRINTING
                )
                queued = build_print_job(
                    session, artifact, printer=printer, state=PrintJobState.QUEUED
                )
                assert (
                    active.id is not None
                    and queued.id is not None
                    and printer.id is not None
                    and user.id is not None
                )
                active_id, queued_id = active.id, queued.id
                edit, _ = spoolman_editing.read(session)
                target = spoolman_editing.inventory_target(edit, system)
                assert target is not None
                plan = print_spools.plan_from_legacy(7, "Black PLA", 42)
                for job in (active, queued):
                    print_spools.stage_plan(
                        session,
                        job,
                        plan,
                        selection_target=print_spools.VerifiedSpoolTarget(target),
                    )
                print_spools.stage_reports(
                    session,
                    {
                        active_id: [
                            print_spools.ReportedSpool(
                                "spoolman", print_spools.SpoolSnapshot(10, None, None)
                            )
                        ]
                    },
                )
                receipt = build_spool_consumption_receipt(
                    session,
                    printer.id,
                    finished_at=utcnow(),
                    state=SpoolConsumptionState.APPLIED,
                    print_job_id=1000,
                    spool_id=7,
                    spool_selection_target=target,
                )
                receipt_id = receipt.id
                actor = spool_reservations.StockActor(user.id, user.auth_version)
            command.upgrade(config, REVISION)
            # A saved reservation by itself is not evidence that the operator
            # confirmed the printer's physical mismatch.
            historical = Table(
                "spool_reservation_plans", MetaData(), autoload_with=engine
            )
            identities = {"7": [42, "pla", "aa0000"]}
            with engine.begin() as writer:
                writer.execute(
                    historical.insert().values(job_id=queued_id, identities=identities)
                )
            command.upgrade(config, "head")
            upgraded = Table(
                "spool_reservation_plans", MetaData(), autoload_with=engine
            )
            with engine.connect() as reader:
                saved = reader.execute(upgraded.select()).mappings().one()
                assert saved["job_id"] == queued_id
                assert saved["identities"] == identities
                assert saved["compatibility_confirmation"] is None
            with Session(engine) as session:
                plans = print_spools.spools_for_jobs(session, [active_id, queued_id])
                assert plans[active_id].planned == plan
                assert plans[active_id].reported[0].spool.spool_id == 10
                assert plans[queued_id].planned == plan
                assert (
                    session.get_one(PrintJob, queued_id).spool_selection_target
                    == target
                )
                assert receipt_id is not None
                assert (
                    session.get_one(SpoolConsumptionReceipt, receipt_id).state
                    is SpoolConsumptionState.APPLIED
                )
                retained = session.exec(select(SpoolReservationAttempt)).one()
                assert retained.job_id == active_id
                assert retained.state is StockAttemptState.COMMAND_PENDING
                assert retained.demands_g == {"7": None}
                assert spool_reservations.read_accounting(session, actor) == ()
        finally:
            engine.dispose()
