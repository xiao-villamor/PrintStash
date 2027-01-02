"""What a notice about a print says matches what the app shows for that print.

The hub is told what a printer reports, and the queued notice is read back.
"""

from __future__ import annotations

import json
from datetime import timedelta

import pytest
from printstash_core.printers.faults import FaultCause, FaultPart
from sqlmodel import Session, col, select

from app.core.time import utcnow
from app.db.models import (
    File,
    NotificationDelivery,
    NotificationEventType,
    Printer,
    PrinterProvider,
    PrintJob,
    PrintJobState,
    ScheduleHoldReason,
)
from app.modules.administration.runtime_config import set_notifications_enabled
from app.modules.printing import needs_you, print_notices
from app.modules.printing.unattributed import ensure_unattributed_artifact
from tests.factories import (
    build_file,
    build_model,
    build_notification_channel,
    build_print_job,
    build_printer,
)

SHA = "0123456789ab"
TYPED = "Caja_<v2> & tapa: 花盆.gcode"


@pytest.fixture
def printer(db_session: Session) -> Printer:
    return build_printer(
        db_session, name="Workshop", provider=PrinterProvider.BAMBU_LAN
    )


@pytest.fixture
def running(db_session: Session, printer: Printer) -> PrintJob:
    return _delivered(db_session, printer)


@pytest.fixture
def notices(db_session: Session):
    """What was queued for a channel that asked for every event, oldest first."""
    set_notifications_enabled(db_session, True)
    build_notification_channel(
        db_session, events=[event.value for event in NotificationEventType]
    )

    def read() -> list[dict[str, object]]:
        db_session.expire_all()
        rows = db_session.exec(
            select(NotificationDelivery.context_json).order_by(
                col(NotificationDelivery.id)
            )
        )
        return [json.loads(row) for row in rows]

    return read


def _delivered(session: Session, printer: Printer, **overrides: object) -> PrintJob:
    """A print PrintStash sent, under the name it gives a file on a printer."""
    artifact = build_file(session, build_model(session, "Box"), filename=TYPED)
    values: dict[str, object] = {
        "state": PrintJobState.PRINTING,
        "remote_filename": f"Caja_v2__vault-f{artifact.id}-{SHA}.gcode",
        "started_at": utcnow(),
        **overrides,
    }
    return build_print_job(session, artifact, printer=printer, **values)


class TestOutcome:
    def test_a_print_nobody_saw_end_says_so(
        self, hub, printer, running, notices
    ) -> None:
        hub._sync_active_job_db(printer.id, "idle", None, 0.0, {})

        [notice] = notices()
        assert notice["event"] == "print_failed"
        assert notice["outcome_unknown"] is True
        assert notice["error"] == "provider_job_disappeared"

    def test_an_end_the_printer_does_not_explain_says_so(
        self, hub, printer, running, notices
    ) -> None:
        hub._sync_active_job_db(
            printer.id, "error", running.remote_filename, 0.4, {"message": ""}
        )

        [notice] = notices()
        assert notice["outcome_unknown"] is True
        assert notice["error"] == "print_end_unexplained"

    def test_a_failure_the_printer_reports_is_a_known_outcome(
        self, hub, printer, running, notices
    ) -> None:
        hub._sync_active_job_db(
            printer.id,
            "error",
            running.remote_filename,
            0.4,
            {"message": 0x03008004},
        )

        [notice] = notices()
        assert notice["outcome_unknown"] is False

    def test_only_a_failure_speaks_of_its_outcome(
        self, hub, printer, running, notices
    ) -> None:
        hub._sync_active_job_db(
            printer.id, "complete", running.remote_filename, 1.0, {}
        )

        [notice] = notices()
        assert "outcome_unknown" not in notice


class TestName:
    @pytest.mark.parametrize("state", ["complete", "cancelled", "error", "paused"])
    def test_a_delivered_file_has_the_name_its_owner_typed(
        self, hub, printer, running, notices, state
    ) -> None:
        delivery_name = running.remote_filename

        hub._sync_active_job_db(printer.id, state, delivery_name, 0.4, {})

        [notice] = notices()
        assert notice["display_name"] == TYPED
        assert notice["filename"] == delivery_name

    def test_a_held_print_has_the_name_its_owner_typed(
        self, db_session, printer, notices
    ) -> None:
        job = _delivered(
            db_session,
            printer,
            state=PrintJobState.QUEUED,
            hold_reason=ScheduleHoldReason.WINDOW_MISSED,
        )

        needs_you.held(db_session, [job.id])
        db_session.commit()

        [notice] = notices()
        assert notice["display_name"] == TYPED

    def test_a_print_started_at_the_printer_has_the_name_the_printer_shows(
        self, hub, db_session, printer, notices
    ) -> None:
        file_id, _ = ensure_unattributed_artifact(db_session)
        build_print_job(
            db_session,
            db_session.get_one(File, file_id),
            printer=printer,
            remote_filename="plate_1.gcode",
            state=PrintJobState.PRINTING,
            source="external",
            started_at=utcnow() - timedelta(minutes=5),
            external_display_name="My vase",
            external_gcode_file="Metadata/plate_1.gcode",
        )

        hub._sync_active_job_db(printer.id, "complete", "plate_1.gcode", 1.0, {})

        [notice] = notices()
        assert notice["display_name"] == "My vase"
        assert notice["model_name"] is None


class TestReason:
    def test_every_cause_has_its_words(self) -> None:
        assert set(print_notices._FAULTS) == set(FaultCause)

    def test_every_part_has_its_words(self) -> None:
        assert set(print_notices._PARTS) == set(FaultPart)

    @pytest.mark.parametrize(
        ("provider", "variant", "message", "expected"),
        [
            pytest.param(
                PrinterProvider.BAMBU_LAN,
                None,
                0x07008011,
                ("the filament ran out", "the AMS", "0700_8011"),
                id="bambu-known",
            ),
            pytest.param(
                PrinterProvider.BAMBU_LAN,
                None,
                0x0500808F,
                (None, "the main board", "0500_808F"),
                id="bambu-part-only",
            ),
            pytest.param(
                PrinterProvider.BAMBU_LAN,
                None,
                0x99008001,
                (None, None, "9900_8001"),
                id="bambu-unknown",
            ),
            pytest.param(
                PrinterProvider.ELEGOO_CENTAURI,
                "elegoo_centauri_carbon_2",
                "101",
                ("the bed does not heat", None, "101"),
                id="elegoo-known",
            ),
            pytest.param(
                PrinterProvider.ELEGOO_CENTAURI,
                "elegoo_centauri_carbon_2",
                "1299",
                (None, None, "1299"),
                id="elegoo-unknown",
            ),
        ],
    )
    def test_a_makers_code_is_explained_as_far_as_it_is_known(
        self, hub, db_session, notices, provider, variant, message, expected
    ) -> None:
        printer = build_printer(db_session, provider=provider, provider_variant=variant)
        job = _delivered(db_session, printer)

        hub._sync_active_job_db(
            printer.id, "error", job.remote_filename, 0.4, {"message": message}
        )

        notice = notices()[0]
        told = (notice["cause"], notice["fault_part"], notice["fault_code"])
        assert told == expected
        assert notice["error"] == str(message)

    @pytest.mark.parametrize(
        ("provider", "message", "error"),
        [
            pytest.param(
                PrinterProvider.BAMBU_LAN, "", "print_end_unexplained", id="no-code"
            ),
            pytest.param(
                PrinterProvider.MOONRAKER, "MCU shutdown", "MCU shutdown", id="words"
            ),
            pytest.param(PrinterProvider.MOONRAKER, "1211", "1211", id="other-maker"),
        ],
    )
    def test_what_is_no_makers_code_is_left_as_the_printer_said_it(
        self, hub, db_session, notices, provider, message, error
    ) -> None:
        printer = build_printer(db_session, provider=provider)
        job = _delivered(db_session, printer)

        hub._sync_active_job_db(
            printer.id, "error", job.remote_filename, 0.4, {"message": message}
        )

        notice = notices()[0]
        assert notice["error"] == error
        assert "fault_code" not in notice
