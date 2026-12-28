"""A print seen ending is photographed once, soon, and never in the status path.

The bed may be cleared minutes after a print, so what matters is as much which
prints get no photo: one that ended while nobody watched, one that came from the
printer's history, one whose camera answered too late.
"""

import asyncio
from datetime import timedelta

import pytest
from sqlmodel import Session, select

from app.core.time import ensure_utc, utcnow
from app.db.models import (
    Job,
    JobKind,
    JobState,
    NotificationDelivery,
    NotificationEventType,
    NotificationTarget,
    PrintJob,
    PrintJobState,
    PrintPhoto,
    PrintPhotoKind,
    PrintPhotoRequest,
)
from app.modules.administration.runtime_config import set_notifications_enabled
from app.modules.notifications import notifications
from app.modules.printing import run_reconciliation
from app.modules.printing.camera_media import sources
from app.modules.printing.camera_media.frames import Frame, image_frame
from app.modules.printing.finish_photos import FinishPhotoSource
from app.modules.work import nudge
from tests.factories import jpeg_bytes

FILE = "cube.gcode"


class Camera:
    """Every camera on the network: what it was asked, and what it answers."""

    def __init__(self) -> None:
        self.asked = 0
        self.failures = 0

    async def snapshot(self, _source: object, **_options: object) -> Frame:
        self.asked += 1
        if self.asked <= self.failures:
            raise OSError("camera offline")
        return image_frame(jpeg_bytes())


@pytest.fixture
def camera(monkeypatch: pytest.MonkeyPatch) -> Camera:
    camera = Camera()
    monkeypatch.setattr(sources, "snapshot", camera.snapshot)
    return camera


@pytest.fixture
def printer(make_printer, make_printer_camera):
    printer = make_printer("Photographed")
    make_printer_camera(printer.id)
    return printer


@pytest.fixture
def report(hub):
    """One report from the printer, as its connection delivers it."""

    def _report(printer, state: str, progress: float = 1.0) -> None:
        asyncio.run(
            hub._sync_active_job(printer.id, state, FILE, progress, {}),
        )

    return _report


@pytest.fixture
def finished(report):
    """A print watched from its first layer to its end."""

    def _finished(printer, state: str = "complete") -> None:
        report(printer, "printing", 0.5)
        report(printer, state)

    return _finished


def _owed(session: Session) -> list[int]:
    session.expire_all()
    return list(session.exec(select(PrintPhotoRequest.job_id)))


def _photos(session: Session) -> list[PrintPhoto]:
    session.expire_all()
    return list(session.exec(select(PrintPhoto)))


class TestRequest:
    @pytest.mark.parametrize(
        ("reported", "state"),
        [("complete", PrintJobState.COMPLETED), ("error", PrintJobState.FAILED)],
    )
    def test_a_print_seen_ending_is_owed_a_photo(
        self, db_session, printer, camera, finished, reported, state
    ) -> None:
        finished(printer, reported)

        [job] = db_session.exec(select(PrintJob)).all()
        assert job.state is state
        assert _owed(db_session) == [job.id]
        assert camera.asked == 0

    def test_a_cancelled_print_is_not_photographed(
        self, db_session, printer, camera, finished
    ) -> None:
        finished(printer, "cancelled")

        assert _owed(db_session) == []

    def test_a_print_that_ended_unwatched_is_not_photographed(
        self, db_session, printer, camera, report
    ) -> None:
        report(printer, "complete")

        [job] = db_session.exec(select(PrintJob)).all()
        assert job.state is PrintJobState.COMPLETED
        assert _owed(db_session) == []

    def test_a_print_that_ended_during_an_outage_is_not_photographed(
        self, db_session, printer, camera, report, hub
    ) -> None:
        report(printer, "printing", 0.5)
        hub._runs = run_reconciliation.RunMemory()

        report(printer, "complete")

        [job] = db_session.exec(select(PrintJob)).all()
        assert job.state is PrintJobState.COMPLETED
        assert _owed(db_session) == []

    def test_a_print_that_vanished_is_not_photographed(
        self, db_session, printer, camera, report
    ) -> None:
        report(printer, "printing", 0.5)

        report(printer, "standby")

        [job] = db_session.exec(select(PrintJob)).all()
        assert job.state is PrintJobState.FAILED
        assert _owed(db_session) == []

    def test_a_printer_without_an_enabled_camera_is_owed_nothing(
        self, db_session, make_printer, make_printer_camera, camera, finished
    ) -> None:
        printer = make_printer()
        make_printer_camera(printer.id, enabled=False)

        finished(printer)

        assert _owed(db_session) == []

    def test_a_printer_with_its_photos_off_is_owed_nothing(
        self, db_session, printer, camera, finished
    ) -> None:
        printer.photo_on_finish = False
        db_session.add(printer)
        db_session.commit()

        finished(printer)

        assert _owed(db_session) == []

    def test_a_repeated_outcome_asks_for_no_second_photo(
        self, db_session, printer, camera, finished, report, work_engine
    ) -> None:
        finished(printer)
        work_engine.drain()

        report(printer, "complete")

        assert _owed(db_session) == []
        assert camera.asked == 1


class TestPhotograph:
    def test_keeps_the_photo_with_its_print(
        self, db_session, printer, camera, finished, work_engine
    ) -> None:
        finished(printer)

        work_engine.drain()

        [job] = db_session.exec(select(PrintJob)).all()
        [photo] = _photos(db_session)
        assert (photo.job_id, photo.kind) == (job.id, PrintPhotoKind.FINISH)
        assert _owed(db_session) == []

    def test_asks_again_while_the_camera_is_away(
        self, db_session, printer, camera, finished, work_engine
    ) -> None:
        camera.failures = 2
        finished(printer)

        work_engine.drain()

        assert camera.asked == 3
        assert len(_photos(db_session)) == 1

    def test_gives_up_on_a_camera_that_never_answers(
        self, db_session, printer, camera, finished, work_engine
    ) -> None:
        camera.failures = 100
        finished(printer)

        work_engine.drain()

        assert camera.asked == 4
        assert _photos(db_session) == []
        assert _owed(db_session) == []
        [state] = db_session.exec(
            select(Job.state).where(Job.kind == JobKind.PRINTING_FINISH_PHOTO)
        ).all()
        assert state is JobState.FAILED

    @pytest.mark.parametrize(
        ("age", "photos"),
        [(timedelta(minutes=4), 1), (timedelta(minutes=6), 0)],
        ids=["soon", "too-late"],
    )
    def test_photographs_only_a_print_that_just_ended(
        self,
        db_session,
        printer,
        camera,
        make_print_job,
        make_file,
        make_model,
        work_engine,
        age,
        photos,
    ) -> None:
        job = make_print_job(
            make_file(make_model()), printer=printer, state=PrintJobState.COMPLETED
        )
        db_session.add(PrintPhotoRequest(job_id=job.id, finished_at=utcnow() - age))
        db_session.commit()

        nudge(JobKind.PRINTING_FINISH_PHOTO)
        work_engine.drain()

        assert camera.asked == photos
        assert len(_photos(db_session)) == photos
        assert _owed(db_session) == []

    def test_a_photo_kept_before_a_crash_is_not_taken_again(
        self,
        db_session,
        printer,
        camera,
        make_print_job,
        make_file,
        make_model,
        make_print_photo,
        work_engine,
    ) -> None:
        job = make_print_job(
            make_file(make_model()), printer=printer, state=PrintJobState.COMPLETED
        )
        kept = make_print_photo(job)
        db_session.add(PrintPhotoRequest(job_id=job.id))
        db_session.commit()

        nudge(JobKind.PRINTING_FINISH_PHOTO)
        work_engine.drain()

        assert camera.asked == 0
        assert [photo.id for photo in _photos(db_session)] == [kept.id]
        assert _owed(db_session) == []


class TestNotification:
    @pytest.fixture
    def waiting(self, db_session, printer, camera, finished):
        """A finished print whose notification waits for the photo."""
        set_notifications_enabled(db_session, True)
        notifications.create_channel(
            db_session,
            name="Phone",
            target=NotificationTarget.NTFY,
            config={"topic": "prints"},
            events=[NotificationEventType.PRINT_COMPLETED.value],
        )
        finished(printer)

        def _due() -> timedelta:
            db_session.expire_all()
            delivery = db_session.exec(select(NotificationDelivery)).one()
            return ensure_utc(delivery.next_retry_at) - utcnow()

        return _due

    @pytest.mark.parametrize("failures", [0, 100], ids=["photo", "no-photo"])
    def test_waits_only_until_the_camera_is_settled(
        self, camera, waiting, work_engine, monkeypatch, failures
    ) -> None:
        monkeypatch.setattr(notifications, "deliver", lambda _delivery: True)
        camera.failures = failures
        assert waiting() > timedelta(seconds=10)

        work_engine.drain()

        assert waiting() <= timedelta()


class TestFinishPhotoSource:
    def test_reports_the_oldest_prints_first(
        self, db_session, printer, make_print_job, make_file, make_model
    ) -> None:
        now = utcnow()
        jobs = [
            make_print_job(make_file(make_model()), printer=printer) for _ in range(3)
        ]
        for minutes, job in enumerate(jobs):
            db_session.add(
                PrintPhotoRequest(
                    job_id=job.id, finished_at=now - timedelta(minutes=minutes)
                )
            )
        db_session.commit()

        items = FinishPhotoSource().pending(db_session, now=now, limit=2)

        assert [item.subject_key for item in items] == [
            f"print/{jobs[2].id}",
            f"print/{jobs[1].id}",
        ]
