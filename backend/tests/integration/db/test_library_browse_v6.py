"""Printer, print-progress and sign-in telemetry leave the browse revision alone.

A printer heartbeat rewrote its row every ~30 s, and each write told every open
library view that its pages were stale: the view re-read every loaded page while
the reader scrolled. Only the columns a listing reads may advance the revision.
"""

from datetime import timedelta

import pytest
from sqlalchemy import text
from sqlmodel import Session

from app.core.time import utcnow
from app.db import library_browse_v6
from app.db.models import FileType, PrinterStatus, PrintJobState
from app.modules.library.model_views.browse import revision
from app.modules.printing.printer_files import upsert_printer_file
from app.schemas.library_browse import BrowseRevisionRead
from tests.factories import identity, library, printers
from tests.fakes.printer_hub import build_hub


def _authority(session: Session) -> BrowseRevisionRead:
    session.commit()
    return revision(session)


@pytest.fixture
def job(db_session: Session):
    printer = printers.build_printer(db_session)
    file = library.build_file(
        db_session, library.build_model(db_session), file_type=FileType.GCODE
    )
    job = printers.build_print_job(db_session, file, printer=printer)
    db_session.commit()
    return job


@pytest.fixture
def unproven_job(db_session: Session):
    """A finished print whose start and end nobody vouched for yet."""
    file = library.build_file(
        db_session, library.build_model(db_session), file_type=FileType.GCODE
    )
    finished_at = utcnow()
    job = printers.build_print_job(
        db_session,
        file,
        printer=printers.build_printer(db_session),
        state=PrintJobState.COMPLETED,
        started_at=finished_at - timedelta(hours=2),
        finished_at=finished_at,
        start_time_known=False,
        finish_time_known=False,
    )
    assert not job.elapsed_known
    return job


class TestTelemetry:
    def test_a_printer_heartbeat_advances_nothing(self, db_session: Session) -> None:
        printer = printers.build_printer(db_session, status=PrinterStatus.READY)
        assert printer.id is not None
        hub = build_hub()
        before = _authority(db_session)

        hub._mark_status_db(printer.id, PrinterStatus.READY, None)
        hub._mark_status_db(printer.id, PrinterStatus.OFFLINE, "connection lost")

        assert _authority(db_session) == before

    def test_seeing_a_printer_file_again_advances_nothing(
        self, db_session: Session
    ) -> None:
        printer = printers.build_printer(db_session)
        printers.build_printer_file(
            db_session, printer, remote_filename="cube.gcode", size_bytes=10
        )
        assert printer.id is not None
        before = _authority(db_session)

        upsert_printer_file(
            db_session,
            printer_id=printer.id,
            remote_filename="cube.gcode",
            size_bytes=10,
        )

        assert _authority(db_session) == before

    @pytest.mark.parametrize(
        "assignment",
        [
            "progress=0.5, external_current_layer=12, external_total_layers=80",
            "filament_used_mm=120.5, filament_used_g=3.1, energy_kwh=0.2",
            "dispatch_attempts=2, dispatch_claimed_at=CURRENT_TIMESTAMP",
            "start_requested_at=CURRENT_TIMESTAMP",
            "start_confirmed_at=CURRENT_TIMESTAMP",
            "spool_selection_target='spoolman-target-e0123456789abcdef0123456789abcdef-v1'",
            "updated_at=CURRENT_TIMESTAMP",
        ],
        ids=[
            "progress",
            "running-material",
            "dispatch",
            "start-request",
            "start-confirmation",
            "spool-selection",
            "bookkeeping",
        ],
    )
    def test_print_progress_advances_nothing(
        self, db_session: Session, job, assignment: str
    ) -> None:
        before = _authority(db_session)

        db_session.execute(
            text(f"UPDATE print_jobs SET {assignment} WHERE id=:id"), {"id": job.id}
        )

        assert _authority(db_session) == before

    def test_proving_when_a_print_ran_advances_nothing(
        self, db_session: Session, unproven_job
    ) -> None:
        before = _authority(db_session)

        unproven_job.start_time_known = True
        unproven_job.finish_time_known = True

        assert _authority(db_session) == before
        db_session.refresh(unproven_job)
        assert unproven_job.elapsed_known

    def test_touching_a_user_advances_nothing(self, db_session: Session) -> None:
        user = identity.build_user(db_session)
        before = _authority(db_session)

        db_session.execute(
            text("UPDATE users SET updated_at=CURRENT_TIMESTAMP WHERE id=:id"),
            {"id": user.id},
        )

        assert _authority(db_session) == before


class TestListingChanges:
    @pytest.mark.parametrize(
        "assignment",
        [
            "state='COMPLETED', finished_at=CURRENT_TIMESTAMP",
            "actual_duration_s=3600",
            "cost=1.5",
            "deleted_at=CURRENT_TIMESTAMP",
        ],
        ids=["outcome", "duration", "cost", "trash"],
    )
    def test_a_job_fact_a_card_shows_advances_the_revision(
        self, db_session: Session, job, assignment: str
    ) -> None:
        before = _authority(db_session)

        db_session.execute(
            text(f"UPDATE print_jobs SET {assignment} WHERE id=:id"), {"id": job.id}
        )

        assert _authority(db_session).browse_revision != before.browse_revision

    @pytest.mark.parametrize(
        "watched",
        [
            {"finished_at": utcnow() + timedelta(hours=1)},
            {"actual_duration_s": 3600},
        ],
        ids=["corrected-end", "measured-duration"],
    )
    def test_a_listed_fact_beside_the_proof_advances_the_revision(
        self, db_session: Session, unproven_job, watched
    ) -> None:
        before = _authority(db_session)

        for field, value in watched.items():
            setattr(unproven_job, field, value)
        unproven_job.start_time_known = True
        unproven_job.finish_time_known = True

        assert _authority(db_session).browse_revision != before.browse_revision

    @pytest.mark.parametrize(
        "assignment",
        ["name='Renamed'", "deleted_at=CURRENT_TIMESTAMP"],
        ids=["rename", "trash"],
    )
    def test_a_printer_edit_advances_the_revision(
        self, db_session: Session, assignment: str
    ) -> None:
        printer = printers.build_printer(db_session)
        before = _authority(db_session)

        db_session.execute(
            text(f"UPDATE printers SET {assignment} WHERE id=:id"), {"id": printer.id}
        )

        assert _authority(db_session).browse_revision != before.browse_revision

    def test_a_file_leaving_a_printer_advances_the_revision(
        self, db_session: Session
    ) -> None:
        printer = printers.build_printer(db_session)
        row = printers.build_printer_file(db_session, printer)
        before = _authority(db_session)

        db_session.execute(
            text(
                "UPDATE printer_files SET missing_since=CURRENT_TIMESTAMP WHERE id=:id"
            ),
            {"id": row.id},
        )

        assert _authority(db_session).browse_revision != before.browse_revision

    def test_a_heartbeat_beside_a_rename_advances_the_revision(
        self, db_session: Session
    ) -> None:
        printer = printers.build_printer(db_session)
        before = _authority(db_session)

        db_session.execute(
            text(
                "UPDATE printers SET last_seen_at=CURRENT_TIMESTAMP, name='Renamed' "
                "WHERE id=:id"
            ),
            {"id": printer.id},
        )

        assert _authority(db_session).browse_revision != before.browse_revision

    @pytest.mark.parametrize("action", ["insert", "delete"])
    def test_a_job_appearing_or_leaving_advances_the_revision(
        self, db_session: Session, job, action: str
    ) -> None:
        before = _authority(db_session)

        if action == "insert":
            file = library.build_file(
                db_session, library.build_model(db_session), file_type=FileType.GCODE
            )
            printers.build_print_job(db_session, file)
        else:
            db_session.execute(
                text("DELETE FROM print_jobs WHERE id=:id"), {"id": job.id}
            )

        assert _authority(db_session).browse_revision != before.browse_revision


class TestDowngrade:
    def test_uninstalling_restores_v1_then_reinstalling_replaces_it(
        self, db_session: Session
    ) -> None:
        printer = printers.build_printer(db_session)
        heartbeat = text(
            "UPDATE printers SET last_seen_at=CURRENT_TIMESTAMP WHERE id=:id"
        )
        try:
            library_browse_v6.uninstall(db_session.connection())
            assert not library_browse_v6.installed(db_session.connection())
            before = _authority(db_session)
            db_session.execute(heartbeat, {"id": printer.id})
            assert _authority(db_session).browse_revision != before.browse_revision

            library_browse_v6.install(db_session.connection())
            assert library_browse_v6.installed(db_session.connection())
            before = _authority(db_session)
            db_session.execute(heartbeat, {"id": printer.id})
            assert _authority(db_session) == before
        finally:
            # DDL is not rolled back; the shared database must end on v6.
            library_browse_v6.install(db_session.connection())
            db_session.commit()
