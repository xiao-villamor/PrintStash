"""What happens after a print finishes on a printer somebody has to attend to.

Some printers need a human between jobs — a part removed, a bed cleared. Those
are marked `operator_release_required`, and their finished jobs sit at a gate
until somebody answers. There are two answers and they mean opposite things.

**Release** says the machine is ready, and the queue moves on. **Hold** says it
is not — and the important half is that a hold also puts the printer into drain
mode. Without that, the queue would immediately dispatch the next job onto the
machine the operator just said was not ready, which is the exact failure the gate
exists to prevent. The drain reason names the job so the operator can see from
the fleet view why a machine stopped taking work.

A decision is answerable once. Answering twice is either a double-click or two
operators disagreeing, and silently letting the second answer win would undo a
hold somebody made deliberately.

A job restored from a backup waits for the same release, for another reason: the
backup cannot tell whether it has printed since. Holding it says nothing about
the printer, so the only answer it accepts is release.
"""

from __future__ import annotations

from datetime import timedelta

import pytest
from sqlmodel import Session

from app.core.time import utcnow
from app.db.models import (
    DispatchResolution,
    File,
    OperatorGateState,
    Printer,
    PrinterStatus,
    PrintJobState,
    RestoreHoldReason,
    User,
)
from app.db.models.types import DISPATCH_OUTCOME_UNKNOWN
from app.modules.printing import fleet
from tests.factories import build_print_job, build_printer


@pytest.fixture
def gated_printer(db_session: Session) -> Printer:
    return build_printer(
        db_session,
        name="Release gate",
        moonraker_url="http://release-gate",
        status=PrinterStatus.READY,
        operator_release_required=True,
    )


@pytest.fixture
def pending_job(db_session: Session, gated_printer: Printer, artifact: File):
    return build_print_job(
        db_session,
        artifact,
        printer=gated_printer,
        remote_filename="gate.gcode",
        state=PrintJobState.COMPLETED,
        operator_gate_state=OperatorGateState.PENDING,
    )


class TestOperatorDecision:
    def test_releases_the_gate_when_the_operator_says_the_machine_is_ready(
        self, db_session: Session, operator: User, pending_job
    ) -> None:
        decided = fleet.operator_decision(
            db_session, int(pending_job.id), "release", operator
        )

        assert decided.operator_gate_state == OperatorGateState.RELEASED

    def test_holds_the_gate_when_the_operator_says_it_is_not(
        self, db_session: Session, operator: User, pending_job
    ) -> None:
        decided = fleet.operator_decision(
            db_session, int(pending_job.id), "hold", operator
        )

        assert decided.operator_gate_state == OperatorGateState.HELD

    def test_stops_the_held_printer_taking_more_work(
        self,
        db_session: Session,
        operator: User,
        gated_printer: Printer,
        pending_job,
    ) -> None:
        fleet.operator_decision(db_session, int(pending_job.id), "hold", operator)

        db_session.refresh(gated_printer)
        # Without this the queue dispatches the next job straight onto the
        # machine the operator just said was not ready — the exact failure the
        # gate exists to prevent.
        assert gated_printer.drain_mode is True

    def test_names_the_job_in_the_drain_reason(
        self,
        db_session: Session,
        operator: User,
        gated_printer: Printer,
        pending_job,
    ) -> None:
        fleet.operator_decision(db_session, int(pending_job.id), "hold", operator)

        db_session.refresh(gated_printer)
        # The fleet view shows this string; without the job id an operator sees a
        # stopped machine and no way to tell which print stopped it.
        assert gated_printer.drain_reason == f"Operator hold after job {pending_job.id}"

    def test_reports_a_job_that_does_not_exist(
        self, db_session: Session, operator: User
    ) -> None:
        with pytest.raises(fleet.FleetError, match="queue_job_not_found"):
            fleet.operator_decision(db_session, 999_999, "release", operator)

    def test_refuses_a_job_that_is_not_waiting_at_a_gate(
        self, db_session: Session, operator: User, artifact: File, printer: Printer
    ) -> None:
        job = build_print_job(db_session, artifact, printer=printer)

        # Answering a gate that was never raised would release a printer nothing
        # was holding, or double-answer one that is already decided.
        with pytest.raises(fleet.FleetError, match="operator_decision_not_pending"):
            fleet.operator_decision(db_session, int(job.id), "release", operator)

    def test_refuses_an_answer_that_is_neither_release_nor_hold(
        self, db_session: Session, operator: User, pending_job
    ) -> None:
        with pytest.raises(fleet.FleetError, match="operator_decision_invalid"):
            fleet.operator_decision(db_session, int(pending_job.id), "later", operator)

    def test_reports_a_gated_job_with_no_printer(
        self, db_session: Session, operator: User, artifact: File
    ) -> None:
        orphan = build_print_job(
            db_session,
            artifact,
            remote_filename="unassigned.gcode",
            state=PrintJobState.COMPLETED,
            operator_gate_state=OperatorGateState.PENDING,
        )

        # The decision's whole effect is on the printer, so a gate with no
        # printer has nothing to act on and must not report success.
        with pytest.raises(fleet.FleetError, match="printer_not_found"):
            fleet.operator_decision(db_session, int(orphan.id), "release", operator)


class TestTwoPrintsOnOneBed:
    """Nothing prints over a part, so a later print shows that the first is gone."""

    @pytest.fixture
    def printed(self, db_session: Session, gated_printer: Printer, artifact: File):
        """A print that ran for half an hour, starting some hours ago."""

        def _printed(hours_ago: float, **overrides):
            began = utcnow() - timedelta(hours=hours_ago)
            return build_print_job(
                db_session,
                artifact,
                **{
                    "printer": gated_printer,
                    "state": PrintJobState.COMPLETED,
                    "started_at": began,
                    "finished_at": began + timedelta(minutes=30),
                    "operator_gate_state": OperatorGateState.PENDING,
                    **overrides,
                },
            )

        return _printed

    @staticmethod
    def _waiting(session: Session, printer: Printer) -> bool:
        snapshot = fleet.build_routing_snapshot(session)
        return printer.id in snapshot.pending_release_ids

    def test_releasing_the_latest_frees_a_printer_left_with_two_releases(
        self, db_session: Session, operator: User, gated_printer: Printer, printed
    ) -> None:
        """Earlier versions asked for a release after each of the two prints."""
        first, latest = printed(3), printed(1)

        fleet.operator_decision(db_session, int(latest.id), "release", operator)

        db_session.refresh(first)
        assert first.operator_gate_state is OperatorGateState.NOT_REQUIRED
        assert first.operator_decided_at is None
        assert not self._waiting(db_session, gated_printer)

    def test_releasing_the_first_leaves_the_latest_waiting(
        self, db_session: Session, operator: User, gated_printer: Printer, printed
    ) -> None:
        first, latest = printed(3), printed(1)

        fleet.operator_decision(db_session, int(first.id), "release", operator)

        db_session.refresh(latest)
        assert latest.operator_gate_state is OperatorGateState.PENDING
        assert self._waiting(db_session, gated_printer)

    def test_releasing_the_latest_keeps_a_deliberate_hold(
        self, db_session: Session, operator: User, gated_printer: Printer, printed
    ) -> None:
        first, latest = printed(3), printed(1)
        fleet.operator_decision(db_session, int(first.id), "hold", operator)

        fleet.operator_decision(db_session, int(latest.id), "release", operator)

        db_session.refresh(first)
        db_session.refresh(gated_printer)
        assert first.operator_gate_state is OperatorGateState.HELD
        assert gated_printer.drain_mode is True

    def test_holding_the_latest_settles_nothing_else(
        self, db_session: Session, operator: User, printed
    ) -> None:
        first, latest = printed(3), printed(1)

        fleet.operator_decision(db_session, int(latest.id), "hold", operator)

        db_session.refresh(first)
        assert first.operator_gate_state is OperatorGateState.PENDING

    def test_releasing_the_latest_keeps_a_restored_job_waiting(
        self, db_session: Session, operator: User, printed
    ) -> None:
        restored = printed(
            3,
            state=PrintJobState.QUEUED,
            started_at=None,
            finished_at=None,
            operator_gate_state=OperatorGateState.NOT_REQUIRED,
            hold_reason=RestoreHoldReason.RESTORED,
        )

        fleet.operator_decision(db_session, int(printed(1).id), "release", operator)

        db_session.refresh(restored)
        assert restored.hold_reason is RestoreHoldReason.RESTORED

    @pytest.mark.parametrize("resolution", ["cancelled", "failed"])
    def test_closing_a_later_print_asks_for_one_release(
        self, db_session: Session, operator: User, printed, resolution: str
    ) -> None:
        first = printed(3)
        latest = printed(
            1,
            state=PrintJobState.PRINTING,
            finished_at=None,
            operator_gate_state=OperatorGateState.NOT_REQUIRED,
        )

        fleet.resolve_active_job(db_session, int(latest.id), resolution, operator)

        db_session.refresh(first)
        db_session.refresh(latest)
        assert (first.operator_gate_state, latest.operator_gate_state) == (
            OperatorGateState.NOT_REQUIRED,
            OperatorGateState.PENDING,
        )

    def test_confirming_that_a_later_print_happened_asks_for_one_release(
        self, db_session: Session, operator: User, printed
    ) -> None:
        """Nobody saw it start, so only the time of the command dates it."""
        first = printed(3)
        latest = printed(
            1,
            state=PrintJobState.FAILED,
            error=DISPATCH_OUTCOME_UNKNOWN,
            started_at=None,
            start_requested_at=utcnow() - timedelta(hours=1),
            operator_gate_state=OperatorGateState.NOT_REQUIRED,
        )

        fleet.resolve_dispatch(db_session, latest, DispatchResolution.PRINTED, operator)

        db_session.refresh(first)
        db_session.refresh(latest)
        assert (first.operator_gate_state, latest.operator_gate_state) == (
            OperatorGateState.NOT_REQUIRED,
            OperatorGateState.PENDING,
        )


class TestRestoredJob:
    @pytest.fixture
    def restored_job(self, db_session: Session, artifact: File, printer: Printer):
        return build_print_job(
            db_session,
            artifact,
            printer=printer,
            hold_reason=RestoreHoldReason.RESTORED,
        )

    def test_releases_only_the_named_job(
        self, db_session: Session, operator: User, artifact: File, restored_job
    ) -> None:
        other = build_print_job(
            db_session, artifact, hold_reason=RestoreHoldReason.RESTORED
        )

        decided = fleet.operator_decision(
            db_session, int(restored_job.id), "release", operator
        )

        assert decided.hold_reason is None
        db_session.refresh(other)
        assert other.hold_reason is RestoreHoldReason.RESTORED

    def test_refuses_a_second_release(
        self, db_session: Session, operator: User, restored_job
    ) -> None:
        fleet.operator_decision(db_session, int(restored_job.id), "release", operator)

        with pytest.raises(fleet.FleetError, match="operator_decision_not_pending"):
            fleet.operator_decision(
                db_session, int(restored_job.id), "release", operator
            )

    def test_does_not_drain_the_printer_on_hold(
        self, db_session: Session, operator: User, printer: Printer, restored_job
    ) -> None:
        with pytest.raises(fleet.FleetError, match="operator_decision_not_pending"):
            fleet.operator_decision(db_session, int(restored_job.id), "hold", operator)

        db_session.refresh(printer)
        assert printer.drain_mode is False
