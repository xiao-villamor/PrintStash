"""A purge must preserve the evidence needed to resolve stock commitments."""

from datetime import timedelta

import pytest
from sqlmodel import select

from app.core.time import utcnow
from app.db.models import (
    File,
    Model,
    Printer,
    PrintJob,
    PrintJobSpool,
    PrintJobState,
    SpoolReservationAttempt,
    StockAttemptState,
    StorageDeleteIntent,
)
from app.db.models.spool_consumption import SpoolConsumptionResolution
from app.db.models.types import DISPATCH_OUTCOME_UNKNOWN
from app.modules.library import trash
from app.modules.printing import print_spools, spoolman_editing
from app.modules.printing import spool_reservations as stock
from tests.factories import (
    build_model,
    build_print_job,
    build_printer,
    build_stored_file,
    build_system_config,
    build_user,
)


@pytest.fixture
def purge_owner(db_session, storage):
    deleted_at = utcnow() - timedelta(days=30)
    model = build_model(db_session, deleted_at=deleted_at)
    artifact = build_stored_file(db_session, storage, model, filename="plate.gcode")
    printer = build_printer(db_session, deleted_at=deleted_at)
    return model, artifact, printer


def _purge(session, owner, resource):
    model, artifact, printer = owner
    if resource == "file":
        trash.hard_delete_file(session, artifact)
    elif resource == "model":
        trash.hard_delete_model(session, model)
    else:
        trash.hard_delete_printer(session, printer)


def _attempt(session, job, state, *, receipt_id=None):
    attempt = SpoolReservationAttempt(
        job_id=job.id,
        printer_id=job.printer_id,
        plate_index=job.plate_index,
        selection_target=job.spool_selection_target,
        state=state,
        demands_g={"12": "60"},
        receipt_id=receipt_id,
    )
    session.add(attempt)
    session.commit()
    assert attempt.id is not None
    return attempt.id


class TestStockCommitmentPurge:
    @pytest.mark.parametrize("resource", ["file", "model", "printer"])
    @pytest.mark.parametrize(
        "state", [StockAttemptState.CLAIMED, StockAttemptState.COMMAND_PENDING]
    )
    def test_blocks_purge_with_open_commitment(
        self, db_session, storage, purge_owner, resource, state
    ):
        model, artifact, printer = purge_owner
        job = build_print_job(
            db_session,
            artifact,
            printer=printer,
            state=PrintJobState.STARTED,
            spool_selection_target="stock-target",
        )
        ids = model.id, artifact.id, printer.id, job.id
        path = artifact.path
        attempt_id = _attempt(db_session, job, state)

        with pytest.raises(trash.PurgeConflictError, match="stock_accounting_pending"):
            _purge(db_session, purge_owner, resource)
        db_session.rollback()

        assert db_session.get_one(Model, ids[0]).purge_token is None
        assert db_session.get_one(File, ids[1]).purge_token is None
        assert db_session.get(Printer, ids[2]) is not None
        assert db_session.get_one(PrintJob, ids[3]).printer_id == ids[2]
        assert db_session.get_one(SpoolReservationAttempt, attempt_id).job_id == ids[3]
        assert storage.exists(path)
        assert db_session.exec(select(StorageDeleteIntent.id)).first() is None

    @pytest.mark.parametrize(
        ("state", "marker"),
        [
            (PrintJobState.STARTED, {}),
            (PrintJobState.UPLOADING, {"start_requested_at": utcnow()}),
            (PrintJobState.FAILED, {"error": DISPATCH_OUTCOME_UNKNOWN}),
        ],
    )
    def test_blocks_purge_with_legacy_execution(
        self, db_session, purge_owner, state, marker
    ):
        _, artifact, printer = purge_owner
        job = build_print_job(
            db_session, artifact, printer=printer, state=state, **marker
        )
        print_spools.stage_plan(
            db_session,
            job,
            print_spools.plan_from_legacy(12, "PLA Red", 4),
            selection_target=print_spools.VerifiedSpoolTarget("stock-target"),
        )
        db_session.commit()
        job_id = job.id

        with pytest.raises(trash.PurgeConflictError, match="stock_accounting_pending"):
            trash.hard_delete_file(db_session, artifact)
        db_session.rollback()

        assert (
            db_session.exec(
                select(PrintJobSpool).where(PrintJobSpool.print_job_id == job_id)
            )
            .one()
            .spool_id
            == 12
        )

    @pytest.mark.parametrize("resource", ["file", "model", "printer"])
    def test_retains_terminal_accounting_after_purge(
        self, db_session, purge_owner, resource
    ):
        _, artifact, printer = purge_owner
        user = build_user(db_session, superuser=True)
        build_system_config(
            db_session, spoolman_enabled=True, spoolman_base_url="http://spool.test"
        )
        edit, config = spoolman_editing.read(db_session)
        target = spoolman_editing.inventory_target(edit, config)
        assert target is not None
        assert user.id is not None
        actor = stock.StockActor(user.id, user.auth_version)
        job = build_print_job(
            db_session,
            artifact,
            printer=printer,
            state=PrintJobState.COMPLETED,
            spool_selection_target=target,
        )
        job_id = job.id
        attempt_id = _attempt(db_session, job, StockAttemptState.TERMINAL)

        _purge(db_session, purge_owner, resource)
        db_session.commit()

        (pending,) = stock.read_accounting(db_session, actor)
        assert pending.attempt_id == attempt_id
        assert pending.spool_ids == (12,)
        if resource == "printer":
            assert pending.job_id == job_id
            assert db_session.get_one(PrintJob, job_id).printer_id is None
        else:
            assert pending.job_id is None

        stock.stage_accounting_review(
            db_session,
            actor,
            attempt_id,
            expected_version=pending.version,
            resolutions={12: SpoolConsumptionResolution.NO_ADJUSTMENT_NEEDED},
        )
        db_session.commit()
        assert db_session.get_one(SpoolReservationAttempt, attempt_id).state is (
            StockAttemptState.SETTLED
        )

    def test_blocked_model_purge_preserves_sibling_storage(
        self, db_session, storage, purge_owner
    ):
        model, sibling, printer = purge_owner
        blocked = build_stored_file(db_session, storage, model, filename="second.gcode")
        job = build_print_job(
            db_session,
            blocked,
            printer=printer,
            state=PrintJobState.STARTED,
            spool_selection_target="stock-target",
        )
        _attempt(db_session, job, StockAttemptState.COMMAND_PENDING)
        artifacts = [(file.id, file.path) for file in (sibling, blocked)]

        with pytest.raises(trash.PurgeConflictError, match="stock_accounting_pending"):
            trash.hard_delete_model(db_session, model)
        db_session.rollback()

        for file_id, path in artifacts:
            assert db_session.get(File, file_id) is not None
            assert storage.exists(path)
        assert db_session.exec(select(StorageDeleteIntent.id)).first() is None

    @pytest.mark.parametrize("kind", ["unbound_execution", "bound_queue", "settled"])
    def test_purges_without_open_commitment(self, db_session, purge_owner, kind):
        _, artifact, printer = purge_owner
        job = build_print_job(
            db_session,
            artifact,
            printer=printer,
            state={
                "unbound_execution": PrintJobState.STARTED,
                "bound_queue": PrintJobState.QUEUED,
                "settled": PrintJobState.COMPLETED,
            }[kind],
        )
        target = (
            None
            if kind == "unbound_execution"
            else print_spools.VerifiedSpoolTarget("stock-target")
        )
        print_spools.stage_plan(
            db_session,
            job,
            print_spools.plan_from_legacy(12, "PLA Red", 4),
            selection_target=target,
        )
        db_session.commit()
        if kind == "settled":
            _attempt(db_session, job, StockAttemptState.SETTLED)
        job_id = job.id

        trash.hard_delete_file(db_session, artifact)
        db_session.commit()

        assert db_session.get(PrintJob, job_id) is None

    def test_keeps_cleaning_after_blocked_printer(self, db_session, purge_owner):
        _, artifact, printer = purge_owner
        other = build_printer(db_session, trashed=utcnow() - timedelta(days=30))
        job = build_print_job(
            db_session,
            artifact,
            printer=printer,
            state=PrintJobState.STARTED,
            spool_selection_target="stock-target",
        )
        _attempt(db_session, job, StockAttemptState.COMMAND_PENDING)
        printer_id, other_id = printer.id, other.id

        result = trash.gc_soft_deleted(retention_days=1)

        db_session.expire_all()
        assert result["resources_blocked"] >= 1
        assert db_session.get(Printer, printer_id) is not None
        assert db_session.get(Printer, other_id) is None
