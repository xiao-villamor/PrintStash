"""Attempt receipts refuse commands that would rewrite a settled cost.

The API tests cover closing, replay and proposals. These rows pin the service
refusals for unknown attempts, non-admin writers and closed receipts, and the
reads a cost report makes of an archived receipt.
"""

from datetime import timedelta

import pytest
from sqlmodel import Session

from app.core.errors import OperationError
from app.core.time import utcnow
from app.db.models import Model, PrintJobState
from app.db.models.production_attempts import ProductionAttempt, ProductionAttemptSource
from app.modules.printing.expenses import attempt_receipts
from app.schemas.attempt_receipts import ReceiptInput

MANUAL = {"currency": "EUR", "material": "3", "machine": "2", "electricity": "0.05"}


@pytest.fixture
def admin(make_user):
    return make_user("receipt-admin", superuser=True)


@pytest.fixture
def job(make_model, make_file, make_printer, make_print_job):
    model = make_model()
    return make_print_job(
        make_file(model), printer=make_printer(), state=PrintJobState.COMPLETED
    )


def _attempt(db_session: Session, job, **changes: object) -> ProductionAttempt:
    row = ProductionAttempt(
        historical_job_id=job.id,
        job_id=job.id,
        ordinal=1,
        model_id=job.model_id,
        file_id=job.file_id,
        printer_id=job.printer_id,
        source=ProductionAttemptSource.MANUAL,
        progress=1,
        state=PrintJobState.COMPLETED,
        remote_filename="plate.gcode",
        started_at=utcnow() - timedelta(hours=1),
        finished_at=utcnow(),
    )
    for name, value in changes.items():
        setattr(row, name, value)
    db_session.add(row)
    db_session.commit()
    db_session.refresh(row)
    return row


def _command(db_session: Session, attempt: ProductionAttempt, **fields) -> ReceiptInput:
    current = attempt_receipts.preview(db_session, attempt)
    return ReceiptInput(
        version=current.version,
        preview_hash=current.preview_hash,
        manual=MANUAL,
        reason="Meter reading confirmed",
        **fields,
    )


def _code(error: pytest.ExceptionInfo[OperationError]) -> str:
    return error.value.code


class TestAttemptAccess:
    def test_reports_an_unknown_attempt(self, db_session: Session) -> None:
        with pytest.raises(OperationError) as error:
            attempt_receipts.execution(db_session, 999_999)

        assert _code(error) == "attempt_not_found"

    def test_hides_an_attempt_without_a_job(
        self, db_session: Session, admin, job
    ) -> None:
        attempt = _attempt(db_session, job, job_id=None)

        with pytest.raises(OperationError) as error:
            attempt_receipts.execution(db_session, attempt.id, admin)

        assert _code(error) == "attempt_not_found"

    def test_hides_an_attempt_of_another_artifact(
        self, db_session: Session, admin, job, make_file
    ) -> None:
        other = make_file(db_session.get(Model, job.model_id))
        attempt = _attempt(db_session, job, file_id=other.id)

        with pytest.raises(OperationError) as error:
            attempt_receipts.execution(db_session, attempt.id, admin)

        assert _code(error) == "attempt_not_found"

    def test_admin_reads_an_attempt_moved_off_the_job_printer(
        self, db_session: Session, admin, job, make_printer
    ) -> None:
        other = _attempt(db_session, job, printer_id=make_printer().id)
        manual = _attempt(db_session, job, printer_id=None, ordinal=2, is_current=False)

        assert attempt_receipts.execution(db_session, other.id, admin) == other
        assert attempt_receipts.execution(db_session, manual.id, admin) == manual

    def test_member_cannot_read_a_job_without_a_printer(
        self, db_session: Session, make_user, make_model, make_file, make_print_job
    ) -> None:
        job = make_print_job(make_file(make_model()), state=PrintJobState.COMPLETED)
        attempt = _attempt(db_session, job)

        with pytest.raises(OperationError) as error:
            attempt_receipts.execution(db_session, attempt.id, make_user("member"))

        assert _code(error) == "admin_required"

    def test_reports_an_unknown_receipt(self, db_session: Session) -> None:
        with pytest.raises(OperationError) as error:
            attempt_receipts.receipt_attempt(db_session, 999_999)

        assert _code(error) == "receipt_not_found"


class TestReceiptValue:
    def test_open_attempt_is_missing_its_outcome(
        self, db_session: Session, job
    ) -> None:
        attempt = _attempt(db_session, job, state=PrintJobState.PRINTING)

        assert "outcome" in attempt_receipts.preview(db_session, attempt).missing

    def test_ignores_an_energy_field_outside_the_range(
        self, db_session: Session, job
    ) -> None:
        field = {
            "per_job": True,
            "energy_kwh": "-1",
            "provider": "moonraker",
            "name": "job_energy",
            "unit": "kWh",
        }
        attempt = _attempt(db_session, job, energy_fields=[field])

        assert attempt_receipts._provider_fields(attempt) == []

    def test_records_an_entered_energy_total(
        self, db_session: Session, admin, job
    ) -> None:
        attempt = _attempt(db_session, job)
        command = _command(db_session, attempt, energy_kwh="0.25")

        receipt = attempt_receipts.write(db_session, admin, attempt.id, command, "k1")

        assert receipt.energy.energy_mwh == 250_000


class TestReceiptCommands:
    def test_refuses_a_member(self, db_session: Session, make_user, job) -> None:
        attempt = _attempt(db_session, job)
        command = _command(db_session, attempt)

        with pytest.raises(OperationError) as error:
            attempt_receipts.write(
                db_session, make_user("member"), attempt.id, command, "k1"
            )

        assert _code(error) == "admin_required"

    def test_closed_receipt_requires_a_correction(
        self, db_session: Session, admin, job
    ) -> None:
        attempt = _attempt(db_session, job)
        attempt_receipts.write(
            db_session,
            admin,
            attempt.id,
            _command(db_session, attempt, close=True),
            "a",
        )

        with pytest.raises(OperationError) as error:
            attempt_receipts.write(
                db_session, admin, attempt.id, _command(db_session, attempt), "b"
            )

        assert _code(error) == "closed_receipt_requires_correction"

    def test_correction_names_the_current_receipt(
        self, db_session: Session, admin, job
    ) -> None:
        attempt = _attempt(db_session, job)
        closed = attempt_receipts.write(
            db_session,
            admin,
            attempt.id,
            _command(db_session, attempt, close=True),
            "a",
        )
        command = _command(db_session, attempt)

        with pytest.raises(OperationError) as wrong:
            attempt_receipts.write(
                db_session, admin, attempt.id, command, "b", correction=999_999
            )
        db_session.rollback()
        with pytest.raises(OperationError) as reopened:
            attempt_receipts.write(
                db_session,
                admin,
                attempt.id,
                command,
                "c",
                correction=closed.receipt_id,
            )

        assert _code(wrong) == "correction_requires_current_receipt"
        assert _code(reopened) == "closed_receipt_requires_replacement"

    def test_archived_receipt_charges_nothing(
        self, db_session: Session, admin, job
    ) -> None:
        attempt = _attempt(db_session, job)
        command = _command(db_session, attempt, archive=True)
        attempt_receipts.write(db_session, admin, attempt.id, command, "a")

        charge = attempt_receipts.charge_for(db_session, attempt.id)

        assert "archived" in charge.missing
        assert charge.total_micros is None

    def test_pages_receipt_history_from_a_cursor(
        self, db_session: Session, admin, job
    ) -> None:
        attempt = _attempt(db_session, job)
        first = attempt_receipts.write(
            db_session, admin, attempt.id, _command(db_session, attempt), "a"
        )
        second = attempt_receipts.write(
            db_session,
            admin,
            attempt.id,
            _command(db_session, attempt, energy_kwh="1"),
            "b",
        )
        assert first.receipt_id is not None and second.receipt_id is not None

        page = attempt_receipts.history(
            db_session, second.receipt_id, second.receipt_id, 10
        )

        assert [item.receipt_id for item in page.items] == [first.receipt_id]
