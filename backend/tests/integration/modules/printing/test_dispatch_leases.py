"""Dispatch checks the revision before each command and retains unresolved claims."""

from decimal import Decimal
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from printstash_core.printers.models import ProviderError
from sqlalchemy import Engine
from sqlalchemy.exc import OperationalError
from sqlmodel import Session, create_engine, delete, select

from alembic import command
from app.core.time import utcnow
from app.db.migrate import _alembic_config, run_migrations
from app.db.models import (
    DispatchResolution,
    File,
    FileType,
    PrintDispatchResolution,
    PrinterDispatchLease,
    PrintJob,
    PrintJobState,
    SpoolReservationAttempt,
    StockAttemptState,
    StockReason,
    User,
)
from app.db.session import (
    SQLiteSessionFactory,
    get_session_factory,
    override_session_factory,
)
from app.db.url import normalize_database_url
from app.modules.printing import (
    dispatch_leases,
    fleet,
    print_spools,
    spool_reservations,
    spoolman,
    spoolman_editing,
)
from tests.containers import fresh_postgres_database
from tests.factories import (
    a_gcode_artifact,
    build_print_job,
    build_printer,
    build_system_config,
    build_user,
    detached_file,
)
from tests.factories.migration_rows import seed_schema_row
from tests.factories.stock_reservations import build_plain_demand


def _legacy_artifact(engine: Engine) -> File:
    """A G-code artifact written at a revision before Design Versions.

    The current factories also write the version tables, which this revision
    lacks, so the rows go through the schema the database actually has. The
    returned row is detached and carries only what a job needs; the upgrade
    gives the artifact its Model's first version.
    """
    with engine.begin() as connection:
        seed_schema_row(
            connection,
            "models",
            id=1,
            name="Legacy direct send",
            slug="legacy-direct-send",
            hash="1" * 64,
            edit_version=1,
            next_file_version=2,
        )
        seed_schema_row(
            connection,
            "files",
            id=1,
            model_id=1,
            original_filename="legacy-direct-send.gcode",
            path="legacy-direct-send/v1/legacy-direct-send.gcode",
            file_type="GCODE",
            version=1,
            size_bytes=1,
            sha256="2" * 64,
            is_recommended=False,
            is_external=False,
        )
    return detached_file(
        id=1,
        model_id=1,
        original_filename="legacy-direct-send.gcode",
        file_type=FileType.GCODE,
    )


class TestAuthorizeUpload:
    def test_rejects_a_revision_from_another_model(self, make_model, make_file):
        artifact = make_file(make_model(), filename="part.gcode")
        other = make_model()

        with pytest.raises(ProviderError) as raised:
            dispatch_leases.authorize_upload(artifact.id, other.id, managed=False)

        assert raised.value.code == "revision_unavailable"


class TestLockRevision:
    @pytest.mark.postgres
    def test_a_purge_waits_for_the_job_that_locked_the_revision(self):
        url = fresh_postgres_database("lock_revision")
        run_migrations(url)
        engine = create_engine(
            normalize_database_url(url),
            connect_args={"options": "-c lock_timeout=500"},
        )
        try:
            with Session(engine) as sender, Session(engine) as purge:
                artifact = a_gcode_artifact(sender, "Contended plate")
                file_id, model_id = artifact.id, artifact.model_id
                sender.commit()

                assert dispatch_leases.lock_revision(sender, file_id, model_id)

                with pytest.raises(OperationalError, match="lock timeout"):
                    purge.exec(delete(File).where(File.id == file_id))
                purge.rollback()
                build_print_job(sender, sender.get_one(File, file_id))
                sender.commit()
                assert sender.exec(select(PrintJob.file_id)).all() == [file_id]
        finally:
            engine.dispose()


class TestDispatchAttempt:
    @pytest.mark.parametrize("write", ["start", "fail", "withdraw", "complete"])
    def test_a_replaced_attempt_leaves_the_retry_alone(
        self, db_session, make_model, make_file, make_printer, make_print_job, write
    ):
        artifact = make_file(make_model(), filename="part.gcode")
        printer = make_printer()
        retry = make_print_job(
            artifact,
            printer=printer,
            source="vault",
            state=PrintJobState.UPLOADING,
            dispatch_attempts=1,
        )
        assert dispatch_leases.acquire(db_session, printer.id, retry.id)
        db_session.commit()
        replaced = dispatch_leases.DispatchAttempt(retry.id, 0)

        if write == "start":
            with pytest.raises(ProviderError, match="dispatch_outcome_unknown"):
                dispatch_leases.begin_start(replaced)
        elif write == "fail":
            assert not dispatch_leases.fail(db_session, replaced, "printer_offline")
        elif write == "withdraw":
            assert not dispatch_leases.withdraw(db_session, replaced, printer.id)
        else:
            assert not dispatch_leases.complete_upload(db_session, replaced)
        db_session.commit()

        db_session.refresh(retry)
        assert retry.state is PrintJobState.UPLOADING
        assert retry.start_requested_at is None
        lease = db_session.get_one(PrinterDispatchLease, printer.id)
        assert lease.job_id == retry.id


class TestBeginStart:
    def test_preserves_the_first_request_on_replay(
        self, db_session, make_model, make_file, make_printer, make_print_job
    ):
        artifact = make_file(make_model(), filename="part.gcode")
        printer = make_printer()
        job = make_print_job(
            artifact, printer=printer, source="vault", state=PrintJobState.UPLOADING
        )
        job_id, printer_id = job.id, printer.id
        assert dispatch_leases.acquire(db_session, printer_id, job_id)
        db_session.commit()
        attempt = dispatch_leases.DispatchAttempt.of(job)
        requested_at = dispatch_leases.begin_start(attempt)

        with pytest.raises(ProviderError) as raised:
            dispatch_leases.begin_start(attempt)

        assert raised.value.code == "dispatch_outcome_unknown"
        db_session.refresh(job)
        assert job.start_requested_at == requested_at
        assert job.start_confirmed_at is None
        assert db_session.get_one(PrinterDispatchLease, printer_id).job_id == job_id


class TestSettleUnknown:
    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "dialect", ["sqlite", pytest.param("postgres", marks=pytest.mark.postgres)]
    )
    async def test_upgraded_direct_resolution_frees_the_same_spool(
        self, dialect: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        url = (
            fresh_postgres_database("upgrade_direct_resolution")
            if dialect == "postgres"
            else f"sqlite:///{tmp_path / 'direct.sqlite'}"
        )
        config = _alembic_config(url)
        previous_factory = get_session_factory()
        run_migrations(url)
        engine = create_engine(normalize_database_url(url))
        monkeypatch.setattr(
            spoolman.SpoolmanClient,
            "list_spools",
            AsyncMock(
                return_value=[
                    {
                        "id": 7,
                        "filament": {"id": 42, "material": "PLA"},
                        "remaining_weight": 100,
                    }
                ]
            ),
        )
        try:
            artifact = _legacy_artifact(engine)
            with Session(engine) as session:
                user = build_user(session, superuser=True)
                system = build_system_config(
                    session,
                    spoolman_enabled=True,
                    spoolman_base_url="http://stock.test",
                )
                printer = build_printer(session)
                job = build_print_job(
                    session,
                    artifact,
                    printer=printer,
                    source="vault",
                    state=PrintJobState.FAILED,
                    error=dispatch_leases.OUTCOME_UNKNOWN,
                    finished_at=utcnow(),
                    requested_by=None,
                    dispatch_claimed_at=None,
                )
                assert user.id and job.id and printer.id and artifact.id
                actor = spool_reservations.StockActor(user.id, user.auth_version)
                job_id, printer_id, file_id = job.id, printer.id, artifact.id
                edit, _ = spoolman_editing.read(session)
                target = spoolman_editing.inventory_target(edit, system)
                assert target is not None
                plan = print_spools.plan_from_legacy(7, "Black PLA", 42)
                print_spools.stage_plan(
                    session,
                    job,
                    plan,
                    selection_target=print_spools.VerifiedSpoolTarget(target),
                )
                assert dispatch_leases.acquire(session, printer_id, job_id)
                session.commit()

            command.downgrade(config, "d894076ee590")
            command.upgrade(config, "head")
            override_session_factory(SQLiteSessionFactory(engine))
            candidate = spool_reservations.StockCandidate(file_id, None, plan, target)
            with Session(engine) as session:
                build_plain_demand(session, session.get_one(File, file_id), 60)
                retained = session.exec(select(SpoolReservationAttempt)).one()
                assert retained.job_id == job_id
                assert retained.state is StockAttemptState.COMMAND_PENDING
                assert retained.demands_g == {"7": None}

            observation = await spool_reservations.observe(actor, target)
            with Session(engine) as session:
                before = spool_reservations.evaluate(
                    session, actor, candidate, observation, direct=True
                )
                assert before.reason is StockReason.ACCOUNTING_PENDING
                job = session.get_one(PrintJob, job_id)
                assert job.requested_by is None
                assert job.dispatch_claimed_at is None
                fleet.resolve_dispatch(
                    session,
                    job,
                    DispatchResolution.DID_NOT_PRINT,
                    session.get_one(User, actor.user_id),
                )

            fresh = await spool_reservations.observe(actor, target)
            with Session(engine) as session:
                assert session.get(PrinterDispatchLease, printer_id) is None
                resolution = session.exec(select(PrintDispatchResolution)).one()
                assert resolution.resolution is DispatchResolution.DID_NOT_PRINT
                after = spool_reservations.evaluate(
                    session, actor, candidate, fresh, direct=True
                )
                assert after.granted, after
                assert after.required_g == {7: Decimal("60")}
                assert session.exec(select(SpoolReservationAttempt)).all() == []
        finally:
            override_session_factory(previous_factory)
            engine.dispose()
