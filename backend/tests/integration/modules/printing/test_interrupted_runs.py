"""Which report goes on with a job that lost its printer.

Contract: only a run that claims to have begun while the interrupted job was
still open continues it. Anything else is another print, and so another job.
"""

from __future__ import annotations

from datetime import datetime, timedelta

import pytest
from sqlmodel import Session

from app.core.time import utcnow
from app.db.models import (
    FailureCategory,
    Printer,
    PrinterProvider,
    PrintFailure,
    PrintJob,
    PrintJobState,
)
from app.db.models.types import PROVIDER_JOB_DISAPPEARED
from app.modules.printing import interrupted_runs
from app.modules.printing.run_matching import RunReport
from tests.factories import a_gcode_artifact, build_print_job, build_printer

FILE = "bracket.gcode"
PRINTED = timedelta(hours=2)


def _ago(**units: float) -> datetime:
    return utcnow().replace(tzinfo=None) - timedelta(**units)


@pytest.fixture
def lost(db_session: Session) -> PrintJob:
    """A print of two hours that lost its printer ten minutes ago."""
    return build_print_job(
        db_session,
        a_gcode_artifact(db_session, "Bracket", filename=FILE),
        printer=build_printer(db_session, provider=PrinterProvider.MOONRAKER),
        remote_filename=FILE,
        state=PrintJobState.FAILED,
        source="external",
        error=PROVIDER_JOB_DISAPPEARED,
        provider_job_id="000001",
        provider_started_at=_ago(minutes=130),
        started_at=_ago(minutes=130),
        finished_at=_ago(minutes=10),
    )


def _resume(session: Session, job: PrintJob, **changes: object) -> PrintJob | None:
    session.commit()
    assert job.printer_id is not None
    said = {
        "provider": PrinterProvider.MOONRAKER,
        "state": "printing",
        "filename": FILE,
        "run_id": "000002",
        "total_duration": PRINTED.total_seconds(),
        **changes,
    }
    report = RunReport.from_print_stats(
        {name: said[name] for name in ("run_id", "total_duration")},
        printer_id=job.printer_id,
        provider=said["provider"],
        state=said["state"],
        filename=said["filename"],
        observed_at=utcnow(),
    )
    return interrupted_runs.resume(session, report)


class TestResume:
    @pytest.mark.parametrize("run_id", ["000002", None], ids=["named", "unnamed"])
    def test_goes_on_with_the_interrupted_job(
        self, db_session: Session, lost: PrintJob, run_id: str | None
    ) -> None:
        assert _resume(db_session, lost, run_id=run_id) is lost
        assert (lost.provider_job_id, lost.finished_at, lost.error) == (
            None,
            None,
            None,
        )

    def test_keeps_the_cost_rates_of_the_job(
        self, db_session: Session, lost: PrintJob
    ) -> None:
        rates = {"currency": "EUR"}
        lost.production_rates = rates

        _resume(db_session, lost)

        assert lost.production_rates == rates

    def test_goes_on_after_the_history_called_it_a_power_cut(
        self, db_session: Session, lost: PrintJob
    ) -> None:
        assert lost.id is not None
        lost.error = None
        db_session.add(
            PrintFailure(job_id=lost.id, category=FailureCategory.POWER_LOSS)
        )

        assert _resume(db_session, lost) is lost

    @pytest.mark.parametrize(
        "changes",
        [
            pytest.param({"total_duration": 0.0}, id="counts-from-zero"),
            pytest.param({"total_duration": 595.0}, id="began-as-the-job-ended"),
            pytest.param({"total_duration": None}, id="no-elapsed-time"),
            pytest.param({"filename": "plr.gcode"}, id="generated-file"),
            pytest.param({"run_id": "000001"}, id="the-lost-run-itself"),
            pytest.param({"state": "complete"}, id="already-over"),
            pytest.param({"provider": PrinterProvider.PRUSALINK}, id="not-klipper"),
        ],
    )
    def test_a_report_without_the_evidence_is_another_print(
        self, db_session: Session, lost: PrintJob, changes: dict[str, object]
    ) -> None:
        assert _resume(db_session, lost, **changes) is None
        assert lost.provider_job_id == "000001"

    @pytest.mark.parametrize(
        "changes",
        [
            pytest.param({"error": None}, id="another-failure"),
            pytest.param({"state": PrintJobState.CANCELLED}, id="cancelled"),
            pytest.param({"source": "printer_history"}, id="only-in-the-history"),
            pytest.param({"spool_selection_target": "target"}, id="verified-spool"),
        ],
    )
    def test_a_job_that_did_not_lose_its_printer_stays_closed(
        self, db_session: Session, lost: PrintJob, changes: dict[str, object]
    ) -> None:
        for name, value in changes.items():
            setattr(lost, name, value)

        assert _resume(db_session, lost) is None

    def test_an_end_dated_by_a_printer_clock_ahead_proves_nothing(
        self, db_session: Session, lost: PrintJob
    ) -> None:
        """The history closed the job, and PrintStash never saw it stop."""
        assert lost.id is not None
        lost.error = None
        lost.provider_started_at = lost.finished_at = _ago(hours=-4)
        lost.updated_at = _ago(minutes=5)
        db_session.add(
            PrintFailure(job_id=lost.id, category=FailureCategory.POWER_LOSS)
        )

        assert _resume(db_session, lost, total_duration=60.0) is None

    @pytest.mark.parametrize(
        ("state", "finished"),
        [(PrintJobState.COMPLETED, True), (PrintJobState.UPLOADING, False)],
        ids=["printed-since", "being-sent"],
    )
    def test_a_later_job_keeps_the_lost_one_closed(
        self,
        db_session: Session,
        lost: PrintJob,
        state: PrintJobState,
        finished: bool,
    ) -> None:
        build_print_job(
            db_session,
            a_gcode_artifact(db_session, "Clip", filename="clip.gcode"),
            printer=db_session.get(Printer, lost.printer_id),
            remote_filename="clip.gcode",
            state=state,
            started_at=_ago(minutes=8) if finished else None,
            finished_at=_ago(minutes=5) if finished else None,
        )

        assert _resume(db_session, lost) is None
