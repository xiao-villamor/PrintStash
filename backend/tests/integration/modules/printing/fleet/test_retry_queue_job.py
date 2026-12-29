"""Putting a failed job back in the queue, and refusing the ones that cannot be.

A retry re-runs routing from scratch rather than reusing the printer that failed:
the machine may now be draining, in maintenance, or loaded with different
filament, and sending the job straight back at it is how a failing printer
collects a pile of repeat failures.

`retryable` is the flag that separates a failure we understand from one we do
not. A dispatch that failed *before* the printer accepted anything is safe to
send again; one that failed after, or whose outcome is ambiguous, is not — a
retry there could start a second physical print of a job already running. So
`queue_job_not_retryable` is a refusal on purpose, not a missing feature.
"""

from __future__ import annotations

import pytest
from sqlmodel import Session

from app.db.models import (
    CompatibilityPolicy,
    FailureCategory,
    File,
    Printer,
    PrintFailure,
    PrintJobState,
    User,
)
from app.modules.printing import fleet
from app.schemas.fleet import QueueJobCreate
from tests.integration.modules.printing.fleet.conftest import evidence_for


def _queue(session: Session, artifact: File, printer: Printer, user: User):
    return fleet.enqueue_job(
        session,
        QueueJobCreate(
            file_id=int(artifact.id), strategy="manual", printer_id=int(printer.id)
        ),
        user,
    )


class TestRetryQueueJob:
    def test_returns_a_retryable_failure_to_the_queue(
        self, db_session: Session, operator: User, artifact: File, printer: Printer
    ) -> None:
        job = _queue(db_session, artifact, printer, operator)
        job.state = PrintJobState.FAILED
        job.retryable = True
        job.error = "connection refused"
        db_session.add(job)
        db_session.add(PrintFailure(job_id=job.id, category=FailureCategory.UNKNOWN))
        db_session.commit()

        retried = fleet.retry_queue_job(db_session, int(job.id), operator)

        assert retried.state == PrintJobState.QUEUED
        assert retried.error is None
        assert db_session.get(PrintFailure, retried.id) is None

    def test_clears_the_retryable_flag_so_it_is_not_retried_in_a_loop(
        self, db_session: Session, operator: User, artifact: File, printer: Printer
    ) -> None:
        job = _queue(db_session, artifact, printer, operator)
        job.state = PrintJobState.FAILED
        job.retryable = True
        db_session.add(job)
        db_session.commit()

        retried = fleet.retry_queue_job(db_session, int(job.id), operator)

        # Each failure earns its own retry decision; a flag that survived would
        # let one job cycle indefinitely against a printer that keeps refusing.
        assert retried.retryable is False

    def test_refuses_a_failure_whose_outcome_is_not_known_to_be_safe(
        self, db_session: Session, operator: User, artifact: File, printer: Printer
    ) -> None:
        job = _queue(db_session, artifact, printer, operator)
        job.state = PrintJobState.FAILED
        job.retryable = False
        db_session.add(job)
        db_session.commit()

        # The printer may already be printing it. A second dispatch would be a
        # second physical print.
        with pytest.raises(fleet.FleetError, match="queue_job_not_retryable"):
            fleet.retry_queue_job(db_session, int(job.id), operator)

    def test_refuses_a_job_that_has_not_failed(
        self, db_session: Session, operator: User, artifact: File, printer: Printer
    ) -> None:
        job = _queue(db_session, artifact, printer, operator)

        with pytest.raises(fleet.FleetError, match="queue_job_not_retryable"):
            fleet.retry_queue_job(db_session, int(job.id), operator)

    def test_reports_a_job_that_does_not_exist(
        self, db_session: Session, operator: User
    ) -> None:
        with pytest.raises(fleet.FleetError, match="queue_job_not_found"):
            fleet.retry_queue_job(db_session, 999_999, operator)

    @pytest.mark.parametrize(
        ("renamed", "blocked"),
        [
            pytest.param(False, None, id="same-facts"),
            pytest.param(
                True, "material_mismatch_confirmation_required", id="printer-changed"
            ),
        ],
    )
    def test_a_retry_checks_the_machine_a_person_accepted(
        self,
        db_session: Session,
        operator: User,
        mk4: Printer,
        voron_gcode: File,
        renamed: bool,
        blocked: str | None,
    ) -> None:
        job = fleet.enqueue_job(
            db_session,
            QueueJobCreate(
                file_id=voron_gcode.id,
                strategy="manual",
                printer_id=mk4.id,
                compatibility_policy=CompatibilityPolicy.ALLOW_MISMATCH,
                compatibility_confirmation=evidence_for(db_session, voron_gcode, mk4),
            ),
            operator,
        )
        job.state = PrintJobState.FAILED
        job.retryable = True
        if renamed:
            mk4.model_name = "MINI"
        db_session.commit()

        retried = fleet.retry_queue_job(db_session, int(job.id), operator)

        assert (retried.state, retried.blocked_reason) == (
            PrintJobState.QUEUED,
            blocked,
        )
