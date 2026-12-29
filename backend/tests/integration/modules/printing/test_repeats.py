"""The bot repeats a print by the rule of "Queue again" in the web.

`canQueueAgain` in frontend/src/components/fleet-add-job.tsx is that rule: the two
have to offer the same prints, or a chat repeats what the web refuses.
"""

import pytest
from sqlmodel import Session

from app.core.time import utcnow
from app.db.models import PrintJobFeedAssignment, PrintJobState, RoutingStrategy
from app.modules.printing import repeats
from app.schemas.feed_assignments import FeedSelection
from tests.factories import (
    a_gcode_artifact,
    build_print_job,
    build_printer,
    build_user,
    print_job_config,
)

REPEATABLE = {
    "printer_id": 1,
    "model_id": 1,
    "file_id": 1,
    "state": PrintJobState.COMPLETED,
    "source": "vault",
    "artifact_evidence": "vault",
    "started_at": utcnow(),
}


class TestCanRepeat:
    @pytest.mark.parametrize(
        ("change", "expected"),
        [
            pytest.param({}, True, id="completed"),
            pytest.param({"state": PrintJobState.FAILED}, True, id="failed"),
            pytest.param({"state": PrintJobState.CANCELLED}, True, id="cancelled"),
            pytest.param({"state": PrintJobState.QUEUED}, False, id="queued"),
            pytest.param({"state": PrintJobState.PRINTING}, False, id="printing"),
            pytest.param({"state": PrintJobState.PAUSED}, False, id="paused"),
            pytest.param({"printer_id": None}, False, id="no-printer"),
            pytest.param({"started_at": None}, False, id="only-uploaded"),
            pytest.param(
                {"source": "printer_history", "started_at": None},
                True,
                id="printer-history",
            ),
            pytest.param(
                {"source": "manual", "started_at": None}, True, id="logged-by-hand"
            ),
            pytest.param({"source": "external"}, False, id="started-elsewhere"),
            pytest.param(
                {"artifact_evidence": "metadata_only"}, False, id="unknown-artifact"
            ),
            pytest.param({"batch_id": 4}, False, id="copy-of-a-batch"),
            pytest.param({"deleted_at": utcnow()}, False, id="trashed"),
            pytest.param({"model_id": 0}, False, id="no-model"),
            pytest.param({"file_id": 0}, False, id="no-file"),
        ],
    )
    def test_offers_only_a_finished_print_of_a_saved_revision(
        self, change: dict[str, object], expected: bool
    ) -> None:
        job = print_job_config(**{**REPEATABLE, **change})

        assert repeats.can_repeat(job) is expected


class TestRequest:
    def test_repeats_the_print_on_the_same_printer(self, db_session: Session) -> None:
        printer = build_printer(db_session)
        artifact = a_gcode_artifact(db_session, "Bracket")
        job = build_print_job(
            db_session,
            artifact,
            printer=printer,
            state=PrintJobState.COMPLETED,
            plate_index=2,
        )

        wanted = repeats.request(db_session, job)

        assert (wanted.file_id, wanted.plate_index, wanted.printer_id) == (
            artifact.id,
            2,
            printer.id,
        )
        assert wanted.strategy is RoutingStrategy.MANUAL
        assert wanted.feed_assignment == []

    def test_reuses_the_filament_slots_of_that_print(self, db_session: Session) -> None:
        printer = build_printer(db_session)
        artifact = a_gcode_artifact(db_session, "Bracket")
        job, other = (
            build_print_job(
                db_session, artifact, printer=printer, state=PrintJobState.COMPLETED
            )
            for _ in range(2)
        )
        operator = build_user(db_session)
        slots = [
            FeedSelection(
                filament_index=index,
                slot_key=f"ams:0:{index}",
                expected_material="PLA",
                expected_color=color,
                expected_tray_uuid=tray,
            )
            for index, color, tray in ((0, "#FF0000", "tray-a"), (1, "#00FF00", None))
        ]
        db_session.add_all(
            PrintJobFeedAssignment(
                job_id=used_by, assigned_by=operator.id, **slot.model_dump()
            )
            for used_by, used in ((job.id, reversed(slots)), (other.id, slots[:1]))
            for slot in used
        )
        db_session.commit()

        assert repeats.request(db_session, job).feed_assignment == slots
