"""Changing a queued job after it was queued, without racing another operator.

A queue is a shared surface: two people looking at the same fleet view will both
try to reprioritise the same job. So every edit carries the version it was read
at, and a write based on a stale read is refused rather than merged — the
alternative is one operator's reordering silently undoing the other's.

The material override is the field with a consequence attached. Setting
`ALLOW_MISMATCH` says "print it anyway", and who said so is recorded, because it
is the one decision in the queue that can waste a spool on purpose. An override
with no author is an unattributable one.

`printer_id_required` is a validation the update has to repeat rather than
inherit: switching an existing job to manual routing without naming a printer
leaves it queued for nothing in particular, which reads as a stuck job.

Editing a job a restore left on hold prepares it; it does not release it.
"""

from __future__ import annotations

import pytest
from sqlmodel import Session, select

from app.db.models import (
    CompatibilityPolicy,
    FeedHoldReason,
    File,
    JobPriority,
    Printer,
    PrinterPermission,
    PrinterRole,
    PrinterStatus,
    PrintJob,
    PrintJobFeedAssignment,
    PrintJobState,
    RestoreHoldReason,
    RoutingStrategy,
    SpoolReservationPlan,
    User,
)
from app.modules.printing import fleet, printer_jobs, restored_jobs
from app.schemas.fleet import QueueJobCreate, QueueJobUpdate
from tests.factories import build_model, build_print_job, build_printer, build_user
from tests.factories.printable import build_free_printer, build_printable
from tests.integration.modules.printing.fleet.conftest import (
    evidence_for,
    load_manual_state,
    requiring,
    with_cfs,
)


@pytest.fixture
def grouped_printer(db_session: Session) -> Printer:
    return build_printer(
        db_session,
        name="Fleet edges",
        moonraker_url="http://fleet-edges",
        status=PrinterStatus.READY,
        group="room-a",
    )


def _queue(
    session: Session, artifact: File, printer: Printer, user: User
) -> "fleet.PrintJob":  # type: ignore[name-defined]
    return fleet.enqueue_job(
        session,
        QueueJobCreate(
            file_id=int(artifact.id), strategy="manual", printer_id=int(printer.id)
        ),
        user,
    )


class TestUpdateQueueJob:
    def test_applies_a_new_priority(
        self,
        db_session: Session,
        operator: User,
        artifact: File,
        grouped_printer: Printer,
    ) -> None:
        job = _queue(db_session, artifact, grouped_printer, operator)

        changed = fleet.update_queue_job(
            db_session,
            int(job.id),
            QueueJobUpdate(priority=JobPriority.RUSH, queue_position=1),
            operator,
        )

        assert changed.priority == JobPriority.RUSH

    def test_applies_a_new_target_group(
        self,
        db_session: Session,
        operator: User,
        artifact: File,
        grouped_printer: Printer,
    ) -> None:
        job = _queue(db_session, artifact, grouped_printer, operator)

        changed = fleet.update_queue_job(
            db_session, int(job.id), QueueJobUpdate(target_group="room-a"), operator
        )

        assert changed.target_group == "room-a"

    def test_records_who_allowed_a_material_mismatch(
        self,
        db_session: Session,
        operator: User,
        artifact: File,
        grouped_printer: Printer,
    ) -> None:
        job = _queue(db_session, artifact, grouped_printer, operator)

        changed = fleet.update_queue_job(
            db_session,
            int(job.id),
            QueueJobUpdate(
                compatibility_policy=CompatibilityPolicy.ALLOW_MISMATCH,
                strategy=RoutingStrategy.MANUAL,
                printer_id=int(grouped_printer.id),
            ),
            operator,
        )

        # The one queue decision that can waste a spool on purpose, so it must
        # not be unattributable.
        assert changed.material_override_by == operator.id

    def test_refuses_an_edit_based_on_a_stale_read(
        self,
        db_session: Session,
        operator: User,
        artifact: File,
        grouped_printer: Printer,
    ) -> None:
        job = _queue(db_session, artifact, grouped_printer, operator)

        with pytest.raises(fleet.FleetError, match="queue_job_changed"):
            fleet.update_queue_job(
                db_session,
                int(job.id),
                QueueJobUpdate(
                    expected_updated_at=grouped_printer.updated_at,
                    priority=JobPriority.LOW,
                ),
                operator,
            )

    def test_refuses_a_switch_to_manual_routing_with_no_printer(
        self,
        db_session: Session,
        operator: User,
        artifact: File,
        grouped_printer: Printer,
    ) -> None:
        job = _queue(db_session, artifact, grouped_printer, operator)

        # A manual job with no target is queued for nothing in particular, which
        # the operator reads as a stuck job with no explanation.
        with pytest.raises(fleet.FleetError, match="printer_id_required"):
            fleet.update_queue_job(
                db_session,
                int(job.id),
                QueueJobUpdate(strategy=RoutingStrategy.MANUAL),
                operator,
            )

    def test_refuses_a_job_that_has_already_been_dispatched(
        self,
        db_session: Session,
        operator: User,
        artifact: File,
        grouped_printer: Printer,
    ) -> None:
        job = _queue(db_session, artifact, grouped_printer, operator)
        job.state = PrintJobState.PRINTING
        db_session.add(job)
        db_session.commit()

        # The bytes are already on the printer. Editing the row would leave the
        # queue describing a print that is not the one running.
        with pytest.raises(fleet.FleetError, match="queue_job_not_editable"):
            fleet.update_queue_job(
                db_session,
                int(job.id),
                QueueJobUpdate(priority=JobPriority.LOW),
                operator,
            )

    def test_refuses_a_reroute_onto_a_printer_the_filament_cannot_print(
        self,
        db_session: Session,
        operator: User,
        grouped_printer: Printer,
    ) -> None:
        artifact = requiring(db_session, material="PLA", nozzle=0.4)
        job = _queue(db_session, artifact, grouped_printer, operator)
        load_manual_state(db_session, grouped_printer, operator, material="ABS")

        # Rerouting is a second chance to start the wrong print, so it asks for
        # the same confirmation the original enqueue did.
        with pytest.raises(
            fleet.FleetError, match="material_mismatch_confirmation_required"
        ):
            fleet.update_queue_job(
                db_session,
                int(job.id),
                QueueJobUpdate(
                    strategy=RoutingStrategy.MANUAL, printer_id=int(grouped_printer.id)
                ),
                operator,
            )


class TestFileOfAnotherMachine:
    def test_a_reroute_onto_another_machine_asks_first(
        self,
        db_session: Session,
        operator: User,
        mk4: Printer,
        voron: Printer,
        voron_gcode: File,
    ) -> None:
        job = _queue(db_session, voron_gcode, voron, operator)
        move = QueueJobUpdate(
            strategy=RoutingStrategy.MANUAL,
            printer_id=mk4.id,
            compatibility_policy=CompatibilityPolicy.ALLOW_MISMATCH,
        )

        with pytest.raises(
            fleet.FleetError, match="material_mismatch_confirmation_required"
        ):
            fleet.update_queue_job(db_session, int(job.id), move, operator)
        db_session.rollback()
        confirmed = move.model_copy(
            update={
                "compatibility_confirmation": evidence_for(db_session, voron_gcode, mk4)
            }
        )
        moved = fleet.update_queue_job(db_session, int(job.id), confirmed, operator)

        assert (moved.printer_id, moved.blocked_reason) == (mk4.id, None)

    def test_an_edit_that_keeps_the_printer_keeps_the_answer(
        self, db_session: Session, operator: User, mk4: Printer, voron_gcode: File
    ) -> None:
        job = self._accepted(db_session, operator, mk4, voron_gcode)

        fleet.update_queue_job(
            db_session,
            int(job.id),
            QueueJobUpdate(
                strategy=RoutingStrategy.MANUAL,
                printer_id=mk4.id,
                priority=JobPriority.RUSH,
            ),
            operator,
        )

        assert self._saved(db_session, job) == evidence_for(
            db_session, voron_gcode, mk4
        )

    @pytest.mark.parametrize(
        "change",
        [
            pytest.param(
                {"strategy": RoutingStrategy.LEAST_BUSY}, id="automatic-route"
            ),
            pytest.param({"printer": "second"}, id="other-printer"),
        ],
    )
    def test_an_answer_does_not_follow_the_job_elsewhere(
        self,
        db_session: Session,
        operator: User,
        mk4: Printer,
        voron: Printer,
        voron_gcode: File,
        change,
    ) -> None:
        job = self._accepted(db_session, operator, mk4, voron_gcode)
        target = (
            {"strategy": RoutingStrategy.MANUAL, "printer_id": voron.id}
            if "printer" in change
            else change
        )

        moved = fleet.update_queue_job(
            db_session, int(job.id), QueueJobUpdate(**target), operator
        )

        assert moved.printer_id == voron.id
        assert self._saved(db_session, job) is None

    @staticmethod
    def _accepted(session: Session, user: User, printer: Printer, file: File):
        return fleet.enqueue_job(
            session,
            QueueJobCreate(
                file_id=file.id,
                strategy=RoutingStrategy.MANUAL,
                printer_id=printer.id,
                compatibility_policy=CompatibilityPolicy.ALLOW_MISMATCH,
                compatibility_confirmation=evidence_for(session, file, printer),
            ),
            user,
        )

    @staticmethod
    def _saved(session: Session, job) -> str | None:
        plan = session.get(SpoolReservationPlan, job.id)
        return plan.compatibility_confirmation if plan is not None else None


class TestJobHeldByAStation:
    @pytest.mark.parametrize("filaments", [("PLA", "PETG"), ()])
    def test_another_printer_clears_the_hold(
        self, db_session: Session, operator: User, filaments: tuple[str, ...]
    ) -> None:
        station = build_printer(db_session, "K2")
        other = build_free_printer(
            db_session, "Two feeds", machine=None, materials=("PLA", "PETG")
        )
        file = build_printable(
            db_session, build_model(db_session), machine=None, materials=filaments
        )
        job = _queue(db_session, file, station, operator)
        with_cfs(db_session, station)
        claimed = printer_jobs._claim_next_sync()
        db_session.refresh(job)
        held = job.hold_reason

        fleet.update_queue_job(
            db_session,
            int(job.id),
            QueueJobUpdate(strategy=RoutingStrategy.MANUAL, printer_id=other.id),
            operator,
        )

        claim = printer_jobs._claim_next_sync()
        assert claimed is None
        assert held in (FeedHoldReason.UNSUPPORTED, FeedHoldReason.STATE_UNKNOWN)
        assert claim is not None and claim.job_id == job.id


class TestRestoredJob:
    @pytest.mark.parametrize(
        "change",
        [
            {"priority": JobPriority.RUSH},
            {"strategy": RoutingStrategy.LEAST_BUSY},
            {"feed_assignment": []},
        ],
        ids=["priority", "route", "feeds"],
    )
    def test_keeps_the_restore_hold_through_an_edit(
        self,
        db_session: Session,
        operator: User,
        artifact: File,
        grouped_printer: Printer,
        change: dict[str, object],
    ) -> None:
        job = _queue(db_session, artifact, grouped_printer, operator)
        assert job.id is not None and operator.id is not None
        db_session.add(
            PrintJobFeedAssignment(
                job_id=job.id,
                filament_index=0,
                slot_key="ams:0:0",
                expected_material="PLA",
                expected_color="#FF0000",
                assigned_by=operator.id,
            )
        )
        job.hold_reason = RestoreHoldReason.RESTORED
        db_session.add(job)
        db_session.commit()

        changed = fleet.update_queue_job(
            db_session, job.id, QueueJobUpdate(**change), operator
        )

        assert changed.hold_reason is RestoreHoldReason.RESTORED

    @pytest.mark.parametrize(
        ("change", "after_release"),
        [
            ({"strategy": RoutingStrategy.LEAST_BUSY}, FeedHoldReason.REQUIRED),
            ({"feed_assignment": []}, None),
        ],
        ids=["route", "feeds"],
    )
    def test_release_applies_the_filament_hold_the_edit_would_have_set(
        self,
        db_session: Session,
        operator: User,
        artifact: File,
        grouped_printer: Printer,
        change: dict[str, object],
        after_release: FeedHoldReason | None,
    ) -> None:
        job = _queue(db_session, artifact, grouped_printer, operator)
        assert job.id is not None and operator.id is not None
        db_session.add(
            PrintJobFeedAssignment(
                job_id=job.id,
                filament_index=0,
                slot_key="ams:0:0",
                expected_material="PLA",
                expected_color="#FF0000",
                assigned_by=operator.id,
            )
        )
        job.hold_reason = FeedHoldReason.SLOT_EMPTY
        db_session.add(job)
        db_session.commit()
        restored_jobs.hold_all(db_session)
        db_session.commit()
        db_session.expire_all()

        fleet.update_queue_job(db_session, job.id, QueueJobUpdate(**change), operator)
        released = fleet.operator_decision(db_session, job.id, "release", operator)

        assert released.hold_reason is after_release


class TestTurnAmongVisibleJobs:
    """A person who sees some printers counts places among the jobs they see."""

    @pytest.fixture
    def lane(self, db_session: Session, artifact: File, grouped_printer: Printer):
        """Two jobs of a hidden printer around each of the three that are seen."""
        hidden = build_printer(db_session, name="Hidden", moonraker_url="http://hidden")
        jobs = {}
        for position, name in enumerate(("h1", "a", "h2", "b", "h3", "c", "h4"), 1):
            printer = hidden if name.startswith("h") else grouped_printer
            job = build_print_job(
                db_session, artifact, printer=printer, queue_position=position
            )
            jobs[name] = job.id
        return jobs

    @pytest.fixture
    def member(self, db_session: Session, grouped_printer: Printer) -> User:
        user = build_user(db_session, "queue-member")
        db_session.add(
            PrinterPermission(
                user_id=user.id, printer_id=grouped_printer.id, role=PrinterRole.PRINT
            )
        )
        db_session.commit()
        return user

    @pytest.mark.parametrize(
        ("moved", "place", "order"),
        [
            ("a", 2, "h1 h2 b a h3 c h4"),
            ("a", 3, "h1 h2 b h3 c a h4"),
            ("c", 2, "h1 a h2 c b h3 h4"),
            ("c", 1, "h1 c a h2 b h3 h4"),
            ("b", 2, "h1 a h2 b h3 c h4"),
            ("b", 9, "h1 a h2 h3 c b h4"),
        ],
    )
    def test_moves_past_the_jobs_it_was_moved_past(
        self, db_session: Session, lane, member: User, moved, place, order
    ) -> None:
        fleet.update_queue_job(
            db_session, lane[moved], QueueJobUpdate(queue_position=place), member
        )

        assert self._order(db_session, lane) == order

    def test_an_administrator_counts_every_job(
        self, db_session: Session, lane, operator: User
    ) -> None:
        operator.is_superuser = True

        fleet.update_queue_job(
            db_session, lane["c"], QueueJobUpdate(queue_position=2), operator
        )

        assert self._order(db_session, lane) == "h1 c a h2 b h3 h4"

    @staticmethod
    def _order(session: Session, lane: dict[str, int]) -> str:
        names = {job_id: name for name, job_id in lane.items()}
        ordered = session.exec(select(PrintJob.id).order_by(PrintJob.queue_position))
        return " ".join(names[job_id] for job_id in ordered)
