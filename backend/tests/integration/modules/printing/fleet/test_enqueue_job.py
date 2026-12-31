"""Queueing one job, and refusing to start a print that will fail.

`enqueue_job` is where the material check becomes a decision with a consequence.
A proven mismatch does not queue: the loaded filament is not the one the artifact
asks for, and starting it wastes a spool and can damage a nozzle. So it raises
`material_mismatch_confirmation_required` — a *confirmation* rather than a flat
refusal, because the operator may know something the state does not and can
re-send with the mismatch accepted.

The distinction from `unknown` is the point. Only a proven mismatch stops here;
an unproven printer queues normally, or the feature would block most of a fleet
that cannot report its spools.
"""

from __future__ import annotations

import pytest
from sqlmodel import Session, select

from app.core.errors import OperationError
from app.db.models import (
    CollectionRole,
    CompatibilityPolicy,
    File,
    FileType,
    Printer,
    PrintJob,
    RoutingStrategy,
    SpoolReservationPlan,
    User,
)
from app.modules.printing import fleet
from app.modules.printing.plate_reading import PlateReading
from app.schemas.fleet import QueueJobCreate
from tests.factories import build_model, grant_collection_role, grant_printer_role
from tests.factories.printable import build_printable
from tests.integration.modules.printing.fleet.conftest import (
    drain,
    evidence_for,
    load_manual_state,
    with_cfs,
)


class TestEnqueueJob:
    def test_queues_a_job_on_a_printer_whose_state_is_unproven(
        self, db_session: Session, operator: User, printer: Printer, pla_artifact: File
    ) -> None:
        job = fleet.enqueue_job(
            db_session,
            QueueJobCreate(
                file_id=int(pla_artifact.id),
                strategy="manual",
                printer_id=int(printer.id),
            ),
            operator,
        )

        # Nothing is known about this printer's filament. Refusing here would
        # block most of a real fleet.
        assert job.printer_id == printer.id

    def test_refuses_a_known_mismatch_until_the_operator_confirms(
        self, db_session: Session, operator: User, printer: Printer, pla_artifact: File
    ) -> None:
        load_manual_state(db_session, printer, operator, material="ABS")

        with pytest.raises(fleet.FleetError) as error:
            fleet.enqueue_job(
                db_session,
                QueueJobCreate(
                    file_id=int(pla_artifact.id),
                    strategy="manual",
                    printer_id=int(printer.id),
                ),
                operator,
            )

        # A confirmation rather than a flat refusal: the operator may know
        # something the recorded state does not, and can re-send accepting it.
        assert error.value.code == "material_mismatch_confirmation_required"

    def test_refuses_a_plate_that_was_read_from_other_bytes(
        self, db_session: Session, operator: User, printer: Printer, pla_artifact: File
    ) -> None:
        file_id = int(pla_artifact.id)
        reading = PlateReading(file_id, "0" * 64, 10)

        with pytest.raises(OperationError, match="edit_conflict"):
            fleet.enqueue_job(
                db_session,
                QueueJobCreate(
                    file_id=file_id, strategy="manual", printer_id=int(printer.id)
                ),
                operator,
                plate=reading,
            )

        assert db_session.exec(select(PrintJob)).all() == []

    @pytest.mark.parametrize(
        ("remaining", "refusal"),
        [
            pytest.param("printer", "collection_permission_denied", id="collection"),
            pytest.param("collection", "printer_permission_denied", id="printer"),
        ],
    )
    def test_refuses_access_lost_while_the_plate_was_read(
        self,
        db_session: Session,
        make_user,
        make_collection,
        make_model,
        make_file,
        printer: Printer,
        remaining: str,
        refusal: str,
    ) -> None:
        member = make_user()
        collection = make_collection()
        artifact = make_file(
            make_model(collection=collection), file_type=FileType.GCODE
        )
        grants = {
            "collection": lambda: grant_collection_role(
                db_session, member, collection, CollectionRole.EDIT
            ),
            "printer": lambda: grant_printer_role(db_session, member, printer),
        }
        grants[remaining]()

        with pytest.raises(OperationError, match=refusal):
            fleet.enqueue_job(
                db_session,
                QueueJobCreate(
                    file_id=int(artifact.id),
                    strategy="manual",
                    printer_id=int(printer.id),
                ),
                member,
                plate=PlateReading(int(artifact.id), artifact.sha256, None),
            )

        assert db_session.exec(select(PrintJob)).all() == []


class TestStationWithoutSlotChoice:
    @pytest.mark.parametrize(
        ("filaments", "refusal"),
        [
            pytest.param(("PLA", "PETG"), "feed_mapping_unsupported", id="several"),
            pytest.param((), "feed_state_unknown", id="not-recorded"),
        ],
    )
    def test_refuses_what_a_cfs_would_feed_by_itself(
        self,
        db_session: Session,
        operator: User,
        printer: Printer,
        filaments: tuple[str, ...],
        refusal: str,
    ) -> None:
        with_cfs(db_session, printer)
        file = build_printable(
            db_session, build_model(db_session), machine=None, materials=filaments
        )

        with pytest.raises(fleet.FleetError, match=refusal):
            fleet.enqueue_job(
                db_session,
                QueueJobCreate(
                    file_id=file.id, strategy="manual", printer_id=printer.id
                ),
                operator,
            )

        assert db_session.exec(select(PrintJob)).all() == []


class TestFileOfAnotherMachine:
    def _queue(
        self, session: Session, file: File, printer: Printer, user: User, **choice
    ) -> PrintJob:
        return fleet.enqueue_job(
            session,
            QueueJobCreate(
                file_id=file.id,
                strategy=RoutingStrategy.MANUAL,
                printer_id=printer.id,
                **choice,
            ),
            user,
        )

    @pytest.mark.parametrize("policy", list(CompatibilityPolicy))
    def test_asks_before_queueing_it(
        self,
        db_session: Session,
        operator: User,
        mk4: Printer,
        voron_gcode: File,
        policy: CompatibilityPolicy,
    ) -> None:
        with pytest.raises(
            fleet.FleetError, match="material_mismatch_confirmation_required"
        ):
            self._queue(
                db_session, voron_gcode, mk4, operator, compatibility_policy=policy
            )

        assert db_session.exec(select(PrintJob)).all() == []

    def test_queues_it_once_a_person_accepts(
        self, db_session: Session, operator: User, mk4: Printer, voron_gcode: File
    ) -> None:
        evidence = evidence_for(db_session, voron_gcode, mk4)

        job = self._queue(
            db_session,
            voron_gcode,
            mk4,
            operator,
            compatibility_policy=CompatibilityPolicy.ALLOW_MISMATCH,
            compatibility_confirmation=evidence,
        )

        saved = db_session.get_one(SpoolReservationPlan, job.id)
        assert (job.printer_id, job.blocked_reason) == (mk4.id, None)
        assert job.material_override_by == operator.id
        assert (saved.compatibility_confirmation, saved.hold_reason) == (evidence, None)

    def test_an_automatic_job_waits_for_that_machine(
        self,
        db_session: Session,
        operator: User,
        mk4: Printer,
        voron: Printer,
        voron_gcode: File,
    ) -> None:
        drain(db_session, voron)

        job = fleet.enqueue_job(
            db_session,
            QueueJobCreate(file_id=voron_gcode.id, strategy=RoutingStrategy.LEAST_BUSY),
            operator,
        )

        assert (job.printer_id, job.blocked_reason) == (
            None,
            "no_machine_compatible_printer",
        )
