"""The call a button stands for, and the buttons that no longer stand for any.

A print or an alert can go while its message stays in the chat, so a press on it must
ask for nothing instead of acting on something else.
"""

from collections.abc import Callable

import pytest
from sqlmodel import Session

from app.db.models import PrintJob, TelegramAction, TelegramButton
from app.modules.telegram.requests import ApiRequest, of
from tests.factories import a_gcode_artifact, build_print_job, build_printer
from tests.factories.failure_alerts import build_failure_alert
from tests.factories.telegram import build_telegram_button


@pytest.fixture
def job(db_session: Session) -> PrintJob:
    return build_print_job(
        db_session,
        a_gcode_artifact(db_session, "Vase"),
        printer=build_printer(db_session),
    )


@pytest.fixture
def button(
    db_session: Session, job: PrintJob
) -> Callable[[TelegramAction], TelegramButton]:
    return lambda action, **fields: build_telegram_button(
        db_session,
        action=action,
        printer_id=job.printer_id,
        **({"job_id": job.id} | fields),
    )


class TestOf:
    def test_dismisses_the_alert_it_was_sent_with(
        self, db_session: Session, job: PrintJob, button
    ) -> None:
        alert = build_failure_alert(db_session, job)

        asked = of(db_session, button(TelegramAction.DISMISS_ALERT, alert_id=alert.id))

        assert asked == ApiRequest(
            "POST", f"printers/{job.printer_id}/failure-alerts/{alert.id}/dismiss"
        )

    def test_releases_the_bed_of_its_print(
        self, db_session: Session, job: PrintJob, button
    ) -> None:
        assert of(db_session, button(TelegramAction.RELEASE_BED)) == ApiRequest(
            "POST",
            f"fleet/queue/{job.id}/operator-decision",
            json={"action": "release"},
        )

    @pytest.mark.parametrize(
        ("action", "fields"),
        [
            pytest.param(TelegramAction.DISMISS_ALERT, {}, id="alert"),
            pytest.param(TelegramAction.PAUSE, {"job_id": None}, id="print"),
        ],
    )
    def test_asks_nothing_about_what_is_gone(
        self, db_session: Session, button, action: TelegramAction, fields: dict
    ) -> None:
        assert of(db_session, button(action, **fields)) is None

    def test_does_not_repeat_a_print_deleted_meanwhile(
        self, db_session: Session, button
    ) -> None:
        pressed = button(TelegramAction.REPRINT)
        db_session.expunge(pressed)
        pressed.job_id = 987654

        assert of(db_session, pressed) is None

    def test_a_button_that_only_reads_is_no_request(
        self, db_session: Session, button
    ) -> None:
        with pytest.raises(ValueError, match="only reads"):
            of(db_session, button(TelegramAction.SHOW_PRINTERS))
