"""A printer that waits for a person says so once, and only when it matters.

Someone who gets a message for a pause they pressed themselves, or for a full
bed that nothing waits for, turns the notices off. Then the one about the
filament that ran out at midnight reaches nobody either.
"""

import json
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from printstash_core.printers import PrintStage
from printstash_core.printers.bambu_controls import ControlRefusal, refuse
from sqlmodel import Session, col, select

from app.core.time import utcnow
from app.db.models import (
    FeedHoldReason,
    File,
    MaterialSource,
    NotificationDelivery,
    NotificationEventType,
    Printer,
    PrinterProvider,
    PrintJob,
    PrintJobState,
    RoutingStrategy,
    ScheduleHoldReason,
    StartMode,
)
from app.modules.administration.runtime_config import set_notifications_enabled
from app.modules.printing import (
    fleet,
    fleet_overview,
    printer_jobs,
    start_schedule,
)
from app.schemas.fleet import BatchCreate
from tests.factories import (
    a_gcode_artifact,
    build_material_slot,
    build_notification_channel,
    build_print_job,
    build_printer,
    build_user,
)

FILE = "bracket.gcode"
HOUR = timedelta(hours=1)


@pytest.fixture
def artifact(db_session: Session) -> File:
    return a_gcode_artifact(db_session, "Bracket")


@pytest.fixture
def printer(db_session: Session) -> Printer:
    return build_printer(
        db_session,
        name="Workshop",
        provider=PrinterProvider.BAMBU_LAN,
        operator_release_required=True,
    )


@pytest.fixture
def notices(db_session: Session):
    """What reached a channel that asked for these notices, oldest first."""
    set_notifications_enabled(db_session, True)
    build_notification_channel(
        db_session, events=[NotificationEventType.PRINTER_NEEDS_YOU.value]
    )

    def read() -> list[dict[str, object]]:
        db_session.expire_all()
        rows = db_session.exec(
            select(NotificationDelivery.context_json).order_by(
                col(NotificationDelivery.id)
            )
        ).all()
        contexts = [json.loads(row) for row in rows]
        return [
            {
                key: context[key]
                for key in ("need", "cause", "waiting")
                if key in context
            }
            for context in contexts
        ]

    return read


@pytest.fixture
def running(db_session: Session, printer: Printer, artifact: File) -> PrintJob:
    return build_print_job(
        db_session,
        artifact,
        printer=printer,
        state=PrintJobState.PRINTING,
        remote_filename=FILE,
        started_at=utcnow(),
    )


class TestPaused:
    @pytest.mark.parametrize(
        ("stage", "cause"),
        [
            pytest.param(
                PrintStage.PAUSED_FILAMENT_RUNOUT,
                "the filament ran out",
                id="known-cause",
            ),
            pytest.param(None, None, id="printer-does-not-say"),
        ],
    )
    def test_one_pause_sends_one_notice(
        self, hub, printer, running, notices, stage, cause
    ) -> None:
        stats = {} if stage is None else {"stage": stage}
        hub._sync_active_job_db(printer.id, "printing", FILE, 0.4, {})
        for _ in range(3):
            hub._sync_active_job_db(printer.id, "paused", FILE, 0.4, stats)

        assert notices() == [{"need": "paused", "cause": cause}]

    def test_a_second_pause_sends_a_second_notice(
        self, hub, printer, running, notices
    ) -> None:
        for state in ("paused", "printing", "paused"):
            hub._sync_active_job_db(printer.id, state, FILE, 0.4, {})

        assert len(notices()) == 2

    def test_a_pause_pressed_on_the_printer_is_silent(
        self, hub, printer, running, notices
    ) -> None:
        hub._sync_active_job_db(
            printer.id, "paused", FILE, 0.4, {"stage": PrintStage.PAUSED_BY_USER}
        )

        assert notices() == []

    def test_a_pause_that_was_never_sent_silences_nothing(
        self, client: TestClient, auth_headers, printer, running, notices, monkeypatch
    ) -> None:
        async def refused(_provider) -> dict[str, object]:
            raise refuse(ControlRefusal.READ_ONLY)

        monkeypatch.setattr(
            "app.modules.printing.bambu_adapter.BambuLanProvider.pause", refused
        )
        response = client.post(
            f"/api/v1/printers/{printer.id}/pause", headers=auth_headers
        )
        assert response.status_code == 409, response.text

        client.app.state.printer_hub._sync_active_job_db(
            printer.id, "paused", FILE, 0.4, {}
        )

        assert notices() == [{"need": "paused", "cause": None}]

    def test_a_pause_pressed_in_printstash_is_silent(
        self, client: TestClient, auth_headers, printer, running, notices, monkeypatch
    ) -> None:
        async def accepted(_provider) -> dict[str, object]:
            return {}

        monkeypatch.setattr(
            "app.modules.printing.bambu_adapter.BambuLanProvider.pause", accepted
        )
        response = client.post(
            f"/api/v1/printers/{printer.id}/pause", headers=auth_headers
        )
        assert response.status_code == 200, response.text

        client.app.state.printer_hub._sync_active_job_db(
            printer.id, "paused", FILE, 0.4, {}
        )

        assert notices() == []


class TestReleaseBed:
    @pytest.mark.parametrize(
        ("waiting", "expected"),
        [
            pytest.param({}, [{"need": "release_bed", "waiting": 1}], id="waiting"),
            pytest.param(
                {"hold_reason": ScheduleHoldReason.WINDOW_MISSED}, [], id="on-hold"
            ),
            pytest.param(
                {"routing_strategy": RoutingStrategy.LEAST_BUSY},
                [],
                id="may-go-elsewhere",
            ),
            pytest.param(None, [], id="nothing-queued"),
        ],
    )
    def test_a_full_bed_matters_only_when_a_print_waits_for_it(
        self, hub, db_session, printer, artifact, running, notices, waiting, expected
    ) -> None:
        if waiting is not None:
            build_print_job(db_session, artifact, printer=printer, **waiting)

        hub._sync_active_job_db(printer.id, "complete", FILE, 1.0, {})

        assert notices() == expected


class TestHeld:
    def test_a_print_that_missed_its_hours_says_so_once(
        self, db_session, printer, artifact, notices
    ) -> None:
        now = utcnow().replace(tzinfo=None)
        build_print_job(
            db_session,
            artifact,
            printer=printer,
            start_mode=StartMode.CHEAPEST,
            scheduled_start_at=now - 3 * HOUR,
            latest_start_at=now - HOUR,
        )

        for _ in range(2):
            start_schedule.hold_missed(db_session, now)

        assert notices() == [{"need": "print_held"}]

    def test_the_copies_of_a_batch_say_it_together(
        self, db_session, printer, artifact, notices
    ) -> None:
        operator = build_user(db_session, "operator", superuser=True)
        _, jobs = fleet.create_batch(
            db_session,
            BatchCreate(
                file_id=artifact.id,
                quantity=3,
                strategy="manual",
                printer_id=printer.id,
            ),
            operator,
        )
        now = utcnow().replace(tzinfo=None)
        for job in jobs:
            start_schedule.apply(
                job,
                start_schedule.StartPlan(
                    StartMode.CHEAPEST, now - 3 * HOUR, now - HOUR
                ),
            )
        db_session.commit()

        assert start_schedule.hold_missed(db_session, now) == 3
        assert notices() == [{"need": "print_held"}]

    def test_filament_that_cannot_be_confirmed_holds_the_next_print(
        self, db_session, printer, artifact, notices
    ) -> None:
        build_material_slot(
            db_session, printer, slot_key="ams:0:0", source=MaterialSource.BAMBU_AMS
        )
        job = build_print_job(db_session, artifact, printer=printer, plate_index=1)

        for _ in range(2):
            assert printer_jobs._claim_next_sync() is None

        db_session.refresh(job)
        assert job.hold_reason is FeedHoldReason.STATE_UNKNOWN
        assert notices() == [{"need": "print_held"}]


class TestAttention:
    @pytest.mark.parametrize(
        ("reason", "listed"),
        [
            pytest.param("printer_offline", 1, id="blocked"),
            pytest.param(start_schedule.KEPT_FOR_SCHEDULED_PRINT, 0, id="kept"),
        ],
    )
    def test_a_print_that_only_waits_its_turn_needs_nobody(
        self, db_session, printer, artifact, reason, listed
    ) -> None:
        build_print_job(db_session, artifact, printer=printer, blocked_reason=reason)
        operator = build_user(db_session, "operator", superuser=True)

        overview = fleet_overview.read_overview(db_session, operator)

        assert len(overview.attention) == listed
