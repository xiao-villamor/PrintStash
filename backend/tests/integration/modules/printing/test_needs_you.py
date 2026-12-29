"""A printer that waits for a person says so once, and only when it matters.

Someone who gets a message for a pause they pressed themselves, or for a full
bed that nothing waits for, turns the notices off. Then the one about the
filament that ran out at midnight reaches nobody either.
"""

import json
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from printstash_core.printers import (
    HistoryPage,
    PrintCommandFailure,
    PrintStage,
    ProviderError,
    ProviderRun,
    RunOutcome,
)
from printstash_core.printers.bambu_controls import ControlRefusal, refuse
from printstash_core.printers.faults import FaultCause
from printstash_core.printers.native_queue import NativeQueue
from pydantic import SecretStr
from sqlmodel import Session, col, select

from app.core.config import settings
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
from app.db.stored_ids import stored_id
from app.modules.administration.runtime_config import set_notifications_enabled
from app.modules.printing import (
    fleet,
    fleet_overview,
    history_sync,
    history_wait,
    needs_you,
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
                for key in (
                    "need",
                    "cause",
                    "stage",
                    "fault",
                    "fault_code",
                    "waiting",
                )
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


@pytest.fixture
def start_on(db_session: Session, artifact: File):
    """A printer of another maker with a print running on it."""

    def start(provider: PrinterProvider, variant: str | None = None) -> Printer:
        other = build_printer(db_session, provider=provider, provider_variant=variant)
        build_print_job(
            db_session,
            artifact,
            printer=other,
            state=PrintJobState.PRINTING,
            remote_filename=FILE,
            started_at=utcnow(),
        )
        return other

    return start


@pytest.fixture
def press(client: TestClient, auth_headers, printer, running, monkeypatch):
    """Press a control in PrintStash. The printer accepts it or refuses."""

    def control(action: str, refusal: ProviderError | None = None) -> None:
        async def answer(_provider) -> dict[str, object]:
            if refusal is not None:
                raise refusal
            return {}

        monkeypatch.setattr(
            f"app.modules.printing.bambu_adapter.BambuLanProvider.{action}", answer
        )
        response = client.post(
            f"/api/v1/printers/{printer.id}/{action}", headers=auth_headers
        )
        assert (response.status_code == 200) is (refusal is None), response.text

    return control


@pytest.fixture
def report(client: TestClient, printer):
    """What the printer says next, heard by the process that took the press."""

    def heard(state: str, **stats: object) -> None:
        client.app.state.printer_hub._sync_active_job_db(
            printer.id, state, FILE, 0.4, stats
        )

    return heard


class TestPaused:
    @pytest.mark.parametrize(
        ("stage", "told"),
        [
            pytest.param(
                PrintStage.PAUSED_FILAMENT_RUNOUT,
                {"cause": "the filament ran out", "stage": "paused_filament_runout"},
                id="known-cause",
            ),
            pytest.param(None, {"cause": None}, id="printer-does-not-say"),
        ],
    )
    def test_one_pause_sends_one_notice(
        self, hub, printer, running, notices, stage, told
    ) -> None:
        stats = {} if stage is None else {"stage": stage}
        hub._sync_active_job_db(printer.id, "printing", FILE, 0.4, {})
        for _ in range(3):
            hub._sync_active_job_db(printer.id, "paused", FILE, 0.4, stats)

        assert notices() == [{"need": "paused", **told}]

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

    @pytest.mark.parametrize(
        "refusal",
        [
            pytest.param(refuse(ControlRefusal.READ_ONLY), id="never-sent"),
            pytest.param(
                ProviderError("no", code="provider_command_rejected"),
                id="refused-by-the-printer",
            ),
        ],
    )
    def test_a_pause_that_was_refused_silences_nothing(
        self, press, report, notices, refusal
    ) -> None:
        press("pause", refusal)

        report("paused")

        assert notices() == [{"need": "paused", "cause": None}]

    def test_a_pause_pressed_in_printstash_is_silent(
        self, press, report, notices
    ) -> None:
        press("pause")

        report("paused")

        assert notices() == []

    @pytest.mark.parametrize("second", ["pause", "resume"])
    def test_a_press_refused_during_a_pause_leaves_that_pause_silent(
        self, press, report, notices, second
    ) -> None:
        press("pause")
        press(second, ProviderError("busy", code=PrintCommandFailure.IN_PROGRESS))

        report("paused")

        assert notices() == []

    def test_a_pause_refused_during_a_resume_silences_nothing(
        self, press, report, notices
    ) -> None:
        press("resume")
        press("pause", ProviderError("busy", code=PrintCommandFailure.IN_PROGRESS))

        report("paused")

        assert len(notices()) == 1

    @pytest.mark.parametrize("seen", [True, False])
    def test_a_pause_after_a_resume_is_news(self, press, report, notices, seen) -> None:
        press("pause")
        if seen:
            report("paused")
        press("resume")
        report("printing")

        report("paused")

        assert len(notices()) == 1

    def test_a_cause_named_by_the_printer_is_news_after_pressing_pause(
        self, press, report, notices
    ) -> None:
        press("pause")

        report("paused", stage=PrintStage.PAUSED_FILAMENT_RUNOUT)

        assert notices() == [
            {
                "need": "paused",
                "cause": "the filament ran out",
                "stage": PrintStage.PAUSED_FILAMENT_RUNOUT.value,
            }
        ]

    @pytest.mark.parametrize(
        ("error", "code", "fault", "cause"),
        [
            pytest.param(0x0500808F, "0500_808F", None, None, id="meaning-unknown"),
            pytest.param(
                0x05008051,
                "0500_8051",
                "wrong_build_plate",
                "the build plate is not the one the file was sliced for",
                id="other-plate",
            ),
            pytest.param(
                0x07008011,
                "0700_8011",
                "filament_runout",
                "the filament ran out",
                id="ran-out",
            ),
        ],
    )
    def test_a_pause_without_a_cause_names_the_error_of_the_print(
        self, hub, printer, running, notices, error, code, fault, cause
    ) -> None:
        stats = {"stage": PrintStage.HOMING, "message": error}

        hub._sync_active_job_db(printer.id, "paused", FILE, 0.4, stats)

        assert notices() == [
            {"need": "paused", "cause": cause, "fault": fault, "fault_code": code}
        ]

    def test_the_cause_of_the_stage_wins_over_the_error(
        self, hub, printer, running, notices
    ) -> None:
        stats = {"stage": PrintStage.PAUSED_COVER_OPEN, "message": 0x05008051}

        hub._sync_active_job_db(printer.id, "paused", FILE, 0.4, stats)

        assert notices() == [
            {
                "need": "paused",
                "cause": "the cover is open",
                "stage": "paused_cover_open",
            }
        ]

    def test_an_error_is_news_after_pressing_pause(
        self, press, report, notices
    ) -> None:
        press("pause")

        report("paused", message=0x0500808F)

        assert notices() == [
            {
                "need": "paused",
                "cause": None,
                "fault": None,
                "fault_code": "0500_808F",
            }
        ]

    def test_the_code_of_a_cancellation_is_not_a_fault(
        self, hub, printer, running, notices
    ) -> None:
        hub._sync_active_job_db(
            printer.id, "paused", FILE, 0.4, {"message": 0x0300400C}
        )

        assert notices() == [{"need": "paused", "cause": None}]

    @pytest.mark.parametrize(
        ("variant", "code", "fault", "cause"),
        [
            pytest.param(
                "elegoo_centauri_carbon_2",
                "1211",
                "filament_runout",
                "the filament ran out",
                id="known",
            ),
            pytest.param("elegoo_centauri_carbon_2", "1299", None, None, id="unknown"),
            pytest.param(
                "elegoo_centauri_carbon",
                "1",
                "file_damaged",
                "the print file is damaged",
                id="carbon",
            ),
            pytest.param(
                "elegoo_centauri_carbon", "1211", None, None, id="other-model"
            ),
        ],
    )
    def test_a_stopped_elegoo_names_its_fault(
        self, hub, start_on, notices, variant, code, fault, cause
    ) -> None:
        elegoo = start_on(PrinterProvider.ELEGOO_CENTAURI, variant)

        hub._sync_active_job_db(elegoo.id, "paused", FILE, 0.4, {"message": code})

        assert notices() == [
            {"need": "paused", "cause": cause, "fault": fault, "fault_code": code}
        ]

    def test_a_fault_an_elegoo_lists_does_not_explain_a_pause_sent_by_printstash(
        self, hub, start_on, notices
    ) -> None:
        elegoo = start_on(PrinterProvider.ELEGOO_CENTAURI, "elegoo_centauri_carbon_2")
        hub.pause_asked(elegoo.id)

        hub._sync_active_job_db(elegoo.id, "paused", FILE, 0.4, {"message": "705"})

        assert notices() == []

    @pytest.mark.parametrize(
        ("stage", "told"),
        [
            pytest.param(
                PrintStage.PAUSED_NO_FLOW,
                [
                    {
                        "need": "paused",
                        "cause": "no filament flows",
                        "stage": "paused_no_flow",
                    }
                ],
                id="flow-sensor",
            ),
            pytest.param(
                PrintStage.PAUSED_BY_PRINTER,
                [
                    {
                        "need": "paused",
                        "cause": "the printer paused it by itself",
                        "stage": "paused_by_printer",
                    }
                ],
                id="printer",
            ),
            pytest.param(
                PrintStage.PAUSED_BY_APP,
                [{"need": "paused", "cause": None}],
                id="another-app",
            ),
            pytest.param(PrintStage.PAUSED_BY_USER, [], id="on-its-display"),
        ],
    )
    def test_an_ultimaker_says_who_paused(
        self, hub, start_on, notices, stage, told
    ) -> None:
        ultimaker = start_on(PrinterProvider.ULTIMAKER)

        hub._sync_active_job_db(ultimaker.id, "paused", FILE, 0.4, {"stage": stage})

        assert notices() == told

    def test_a_pause_sent_by_printstash_is_silent_when_the_printer_names_an_app(
        self, press, report, notices
    ) -> None:
        press("pause")

        report("paused", stage=PrintStage.PAUSED_BY_APP)

        assert notices() == []

    def test_every_cause_has_its_words(self) -> None:
        assert set(needs_you._FAULTS) == set(FaultCause)

    def test_the_message_of_another_provider_is_not_read_as_a_code(
        self, hub, start_on, notices
    ) -> None:
        voron = start_on(PrinterProvider.MOONRAKER)

        hub._sync_active_job_db(voron.id, "paused", FILE, 0.4, {"message": "83886223"})

        assert notices() == [{"need": "paused", "cause": None}]


class TestCancelThatPausesFirst:
    """A Duet only cancels a paused print, so its cancel shows a pause on the way."""

    @pytest.fixture
    def printer(self, db_session: Session, monkeypatch) -> Printer:
        url = "http://duet.local"
        duet = build_printer(db_session, provider=PrinterProvider.DUET, duet_url=url)
        monkeypatch.setitem(
            settings.frozen.native_printer_queues,
            f"duet:{duet.id}:{url}",
            SecretStr("enabled"),
        )
        return duet

    @pytest.fixture
    def cancel(self, client, auth_headers, printer, running, report, monkeypatch):
        def pressed(failure: ProviderError | None = None, *, pauses: bool = True):
            async def answer(_queue) -> None:
                if pauses:
                    report("paused")
                if failure is not None:
                    raise failure

            monkeypatch.setattr(NativeQueue, "cancel", answer)
            return client.post(
                f"/api/v1/printers/{printer.id}/cancel", headers=auth_headers
            )

        return pressed

    def test_its_pause_is_silent(self, cancel, notices) -> None:
        assert cancel().status_code == 200

        assert notices() == []

    def test_its_pause_is_silent_when_the_cancel_fails(self, cancel, notices) -> None:
        failure = ProviderError("late", code=PrintCommandFailure.UNCONFIRMED)

        assert cancel(failure).status_code == 502

        assert notices() == []

    @pytest.mark.parametrize(
        "failure",
        [
            pytest.param(None, id="cancelled"),
            pytest.param(
                ProviderError("no", code="provider_command_rejected"), id="refused"
            ),
        ],
    )
    def test_a_pause_nobody_saw_silences_no_later_one(
        self, client, printer, cancel, failure
    ) -> None:
        cancel(failure, pauses=False)

        assert client.app.state.printer_hub.last_pause_asked(printer.id) is None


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

    @pytest.mark.parametrize(
        ("waiting", "expected"),
        [
            pytest.param({}, [{"need": "release_bed", "waiting": 1}], id="waiting"),
            pytest.param(
                {"hold_reason": ScheduleHoldReason.WINDOW_MISSED}, [], id="on-hold"
            ),
            pytest.param(None, [], id="nothing-queued"),
        ],
    )
    def test_a_part_that_history_tells_of_follows_the_same_rule_once(
        self, db_session, artifact, notices, monkeypatch, waiting, expected
    ) -> None:
        monkeypatch.setattr(history_sync, "PAGE_SIZE", 1)
        printer = build_printer(
            db_session, operator_release_required=True, created_at=utcnow() - 9 * HOUR
        )
        if waiting is not None:
            build_print_job(db_session, artifact, printer=printer, **waiting)
        runs = [
            ProviderRun(
                filename="away.gcode",
                started_at=utcnow() - hours * HOUR,
                finished_at=utcnow() - (hours - 1) * HOUR,
                outcome=RunOutcome.COMPLETED,
                status="completed",
            )
            for hours in (4, 2)
        ]

        class History:
            async def print_history(self, *, since, limit) -> HistoryPage:
                after = [run for run in runs if run.started_at > since]
                return HistoryPage(tuple(after[:limit]), complete=len(after) <= limit)

        for _ in range(2):
            history_wait.mark_unread(stored_id(printer))
            history_sync.sync_printer(stored_id(printer), lambda _printer: History())

        assert notices() == expected

    def test_a_known_run_read_after_it_does_not_silence_the_notice(
        self, db_session, artifact, notices, monkeypatch
    ) -> None:
        """A run the printer dated ahead comes back in every read, as the last."""
        monkeypatch.setattr(history_sync, "PAGE_SIZE", 1)
        printer = build_printer(
            db_session, operator_release_required=True, created_at=utcnow() - 9 * HOUR
        )
        runs = [
            ProviderRun(
                filename="ahead.gcode",
                started_at=utcnow() + 99 * HOUR,
                finished_at=utcnow() + 100 * HOUR,
                outcome=RunOutcome.COMPLETED,
                status="completed",
            )
        ]

        class History:
            async def print_history(self, *, since, limit) -> HistoryPage:
                after = [run for run in runs if run.started_at > since]
                return HistoryPage(tuple(after[:limit]), complete=len(after) <= limit)

        def read() -> None:
            history_wait.mark_unread(stored_id(printer))
            history_sync.sync_printer(stored_id(printer), lambda _printer: History())

        for _ in range(2):
            read()
        build_print_job(db_session, artifact, printer=printer)
        runs.insert(
            0,
            ProviderRun(
                filename="right.gcode",
                started_at=utcnow() - 2 * HOUR,
                finished_at=utcnow() - HOUR,
                outcome=RunOutcome.COMPLETED,
                status="completed",
            ),
        )

        for _ in range(2):
            read()

        assert notices() == [{"need": "release_bed", "waiting": 1}]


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
