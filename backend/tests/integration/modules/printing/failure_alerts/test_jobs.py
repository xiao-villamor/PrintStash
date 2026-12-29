"""One recurring Job looks at every watched print, whatever breaks around it.

The camera, the detector and PrintStash fail independently and overnight. When
this goes red a failing print goes unnoticed, one problem repeats the same
notification, or a printer nobody asked to watch is photographed.
"""

import json
from datetime import timedelta

import pytest
from sqlmodel import select

from app.core.errors import ErrorKind, OperationError
from app.core.time import ensure_utc, utcnow
from app.db.models import (
    FailureDetector,
    File,
    Job,
    JobKind,
    NotificationDelivery,
    PrintFailureWatch,
    PrintJobState,
    PrintPhoto,
    PrintPhotoKind,
)
from app.db.models.failure_alerts import (
    DetectorProblem,
    FailureAlertState,
    WatchProblem,
)
from app.modules.printing import print_photos
from app.modules.printing.camera_media.network import CameraUnavailable
from app.modules.printing.failure_alerts.detector import DetectorError

WARM_UP_PASSES = 21


@pytest.fixture
def printing(make_failure_detector, watched_printer, start_print, workshop):
    """A print on a watched printer, with a working camera and detector."""
    make_failure_detector()
    return start_print(watched_printer)


@pytest.fixture
def watch_of(db_session):
    def read(job) -> PrintFailureWatch | None:
        db_session.expire_all()
        return db_session.get(PrintFailureWatch, job.id)

    return read


class TestAlert:
    def test_a_print_that_fails_raises_one_alert(
        self, printing, workshop, run_passes, alerts_of
    ) -> None:
        run_passes(WARM_UP_PASSES)
        workshop.score = 0.9

        run_passes(20)

        assert [alert.state for alert in alerts_of(printing)] == [
            FailureAlertState.OPEN
        ]

    def test_a_good_print_raises_nothing(
        self, printing, workshop, run_passes, alerts_of
    ) -> None:
        run_passes(40)

        assert workshop.inspected == 40
        assert alerts_of(printing) == []

    def test_the_alert_keeps_the_photo_that_raised_it(
        self, printing, workshop, run_passes, alerts_of, db_session
    ) -> None:
        workshop.score = 0.9

        run_passes(WARM_UP_PASSES)

        (alert,) = alerts_of(printing)
        photo = db_session.get(PrintPhoto, alert.photo_id)
        assert (photo.job_id, photo.kind) == (printing.id, PrintPhotoKind.ALERT)

    def test_the_alert_is_sent_once_with_its_photo(
        self,
        printing,
        workshop,
        run_passes,
        alerts_of,
        db_session,
        make_notification_channel,
        make_system_config,
    ) -> None:
        make_system_config(notifications_enabled=True)
        make_notification_channel(events=["print_failure_suspected"])
        workshop.score = 0.9

        run_passes(WARM_UP_PASSES + 5)

        (alert,) = alerts_of(printing)
        (delivery,) = db_session.exec(select(NotificationDelivery))
        assert delivery.event_type == "print_failure_suspected"
        assert json.loads(delivery.context_json)["photo_id"] == alert.photo_id

    def test_the_alert_names_the_print_as_the_queue_does(
        self,
        make_failure_detector,
        watched_printer,
        start_print,
        workshop,
        run_passes,
        db_session,
        make_notification_channel,
        make_system_config,
    ) -> None:
        make_failure_detector()
        job = start_print(watched_printer)
        file = db_session.get_one(File, job.file_id)
        file.original_filename = "花盆.gcode"
        job.remote_filename = f"print__vault-f{file.id}-0123456789ab.gcode"
        db_session.commit()
        make_system_config(notifications_enabled=True)
        make_notification_channel(events=["print_failure_suspected"])
        workshop.score = 0.9

        run_passes(WARM_UP_PASSES + 5)

        (delivery,) = db_session.exec(select(NotificationDelivery))
        assert json.loads(delivery.context_json)["display_name"] == "花盆.gcode"

    def test_a_channel_that_did_not_choose_the_event_gets_nothing(
        self,
        printing,
        workshop,
        run_passes,
        db_session,
        make_notification_channel,
        make_system_config,
    ) -> None:
        make_system_config(notifications_enabled=True)
        make_notification_channel(events=["print_completed"])
        workshop.score = 0.9

        run_passes(WARM_UP_PASSES)

        assert db_session.exec(select(NotificationDelivery)).all() == []

    def test_a_photo_that_cannot_be_kept_does_not_lose_the_alert(
        self, printing, workshop, run_passes, alerts_of, monkeypatch
    ) -> None:
        def full(*_args: object) -> PrintPhoto:
            raise OperationError("storage_full", kind=ErrorKind.CAPACITY)

        monkeypatch.setattr(print_photos, "store_print_photo", full)
        workshop.score = 0.9

        run_passes(WARM_UP_PASSES)

        assert [alert.photo_id for alert in alerts_of(printing)] == [None]

    def test_the_alert_ends_with_the_print(
        self, printing, workshop, run_passes, alerts_of, watch_of, db_session
    ) -> None:
        workshop.score = 0.9
        run_passes(WARM_UP_PASSES)
        printing.state = PrintJobState.CANCELLED
        db_session.commit()

        run_passes()

        assert [alert.state for alert in alerts_of(printing)] == [
            FailureAlertState.ENDED
        ]
        assert watch_of(printing) is None


class TestSampling:
    def test_the_next_photo_is_fifteen_seconds_later(
        self, printing, run_passes, watch_of
    ) -> None:
        run_passes()

        wait = ensure_utc(watch_of(printing).due_at) - utcnow()
        assert timedelta(seconds=10) < wait <= timedelta(seconds=15)

    def test_a_photo_that_is_not_due_is_not_taken(
        self, printing, workshop, run_passes
    ) -> None:
        run_passes(5, apart_s=0)

        assert len(workshop.photographed) == 1

    def test_evidence_survives_a_restart(
        self, printing, workshop, run_passes, alerts_of, work_engine
    ) -> None:
        workshop.score = 0.9
        run_passes(WARM_UP_PASSES - 5)
        work_engine.reset()

        run_passes(6, apart_s=20)

        assert len(alerts_of(printing)) == 1

    @pytest.mark.parametrize(
        "state",
        [PrintJobState.QUEUED, PrintJobState.PAUSED, PrintJobState.COMPLETED],
    )
    def test_only_a_print_in_progress_is_photographed(
        self,
        make_failure_detector,
        watched_printer,
        start_print,
        workshop,
        run_passes,
        state,
    ) -> None:
        make_failure_detector()
        start_print(watched_printer, state)

        run_passes(2)

        assert workshop.photographed == []

    def test_a_paused_print_keeps_its_evidence(
        self, printing, workshop, run_passes, watch_of, db_session
    ) -> None:
        run_passes(4)
        printing.state = PrintJobState.PAUSED
        db_session.commit()

        run_passes(4)

        assert watch_of(printing).watched_s == pytest.approx(60, abs=5)
        assert len(workshop.photographed) == 4

    def test_a_printer_that_is_switched_off_is_never_photographed(
        self,
        make_failure_detector,
        make_failure_settings,
        make_printer,
        start_print,
        workshop,
        run_passes,
    ) -> None:
        make_failure_detector()
        switched_off = make_printer()
        make_failure_settings(switched_off, enabled=False)
        start_print(switched_off)
        start_print(make_printer())

        run_passes()

        assert workshop.photographed == []

    def test_nothing_runs_without_a_detector(
        self, watched_printer, start_print, workshop, run_passes, db_session
    ) -> None:
        start_print(watched_printer)

        run_passes()

        kinds = db_session.exec(
            select(Job.kind).where(Job.kind == JobKind.PRINTING_FAILURE_WATCH)
        ).all()
        assert (workshop.photographed, kinds) == ([], [])

    def test_every_watched_print_is_looked_at(
        self,
        make_failure_detector,
        make_failure_settings,
        make_printer,
        start_print,
        workshop,
        run_passes,
    ) -> None:
        make_failure_detector()
        printers = [make_printer() for _ in range(20)]
        for printer in printers:
            make_failure_settings(printer)
            start_print(printer)

        run_passes()

        assert sorted(workshop.photographed) == sorted(p.id for p in printers)


class TestProblems:
    @pytest.mark.parametrize(
        ("answer", "problem"),
        [
            pytest.param(None, WatchProblem.NO_CAMERA, id="no-camera"),
            pytest.param(
                CameraUnavailable("camera_unavailable"),
                WatchProblem.CAMERA_UNAVAILABLE,
                id="camera-off",
            ),
        ],
    )
    def test_a_missing_picture_is_reported(
        self, printing, workshop, run_passes, watch_of, answer, problem
    ) -> None:
        workshop.cameras[printing.printer_id] = answer

        run_passes()

        assert watch_of(printing).problem is problem

    def test_a_camera_that_keeps_failing_is_asked_less_often(
        self, printing, workshop, run_passes, watch_of
    ) -> None:
        workshop.cameras[printing.printer_id] = CameraUnavailable("camera_unavailable")

        run_passes(8, apart_s=300)

        wait = ensure_utc(watch_of(printing).due_at) - utcnow()
        assert timedelta(seconds=290) < wait <= timedelta(seconds=300)

    def test_a_camera_that_answers_again_clears_the_problem(
        self, printing, workshop, run_passes, watch_of
    ) -> None:
        workshop.cameras[printing.printer_id] = CameraUnavailable("camera_unavailable")
        run_passes(3, apart_s=300)
        del workshop.cameras[printing.printer_id]

        run_passes(apart_s=300)

        assert (watch_of(printing).problem, watch_of(printing).failures) == (None, 0)

    def test_a_camera_in_use_is_not_a_problem(
        self, printing, workshop, run_passes, watch_of
    ) -> None:
        workshop.cameras[printing.printer_id] = CameraUnavailable("camera_busy")

        run_passes()

        watch = watch_of(printing)
        assert watch.problem is None
        assert ensure_utc(watch.due_at) - utcnow() <= timedelta(seconds=5)

    def test_a_broken_camera_does_not_stop_the_other_printers(
        self,
        printing,
        workshop,
        run_passes,
        watch_of,
        make_printer,
        make_failure_settings,
        start_print,
    ) -> None:
        other = make_printer()
        make_failure_settings(other)
        healthy = start_print(other)
        workshop.cameras[printing.printer_id] = CameraUnavailable("camera_unavailable")

        run_passes()

        assert watch_of(healthy).observed_at is not None

    def test_a_detector_failure_is_recorded_for_the_settings_screen(
        self, printing, workshop, run_passes, watch_of, db_session
    ) -> None:
        workshop.detector_error = DetectorError(DetectorProblem.TIMEOUT)

        run_passes()

        assert watch_of(printing).problem is WatchProblem.DETECTOR_UNAVAILABLE
        assert db_session.get(FailureDetector, 1).problem is DetectorProblem.TIMEOUT

    def test_a_detector_failure_is_asked_once_for_all_prints(
        self,
        printing,
        workshop,
        run_passes,
        make_printer,
        make_failure_settings,
        start_print,
    ) -> None:
        for _ in range(3):
            printer = make_printer()
            make_failure_settings(printer)
            start_print(printer)
        workshop.detector_error = DetectorError(DetectorProblem.TIMEOUT)

        run_passes()

        assert workshop.inspected == 1

    def test_an_answer_clears_the_detector_problem(
        self, printing, workshop, run_passes, db_session
    ) -> None:
        workshop.detector_error = DetectorError(DetectorProblem.TIMEOUT)
        run_passes()
        workshop.detector_error = None

        run_passes(apart_s=300)

        assert db_session.get(FailureDetector, 1).problem is None
