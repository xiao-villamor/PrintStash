"""A watched print whose camera and detector answer as the test decides."""

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import timedelta

import pytest
from sqlmodel import Session, col, select

from app.core.time import utcnow
from app.db.models import (
    JobKind,
    Printer,
    PrintFailureAlert,
    PrintFailureWatch,
    PrintJob,
    PrintJobState,
)
from app.modules.printing import camera_frames
from app.modules.printing.camera_media.frames import Frame
from app.modules.printing.failure_alerts import detector
from app.modules.printing.failure_alerts.detector import Detector
from app.modules.printing.failure_alerts.photos import DetectorPhoto
from app.modules.work.submission import nudge_after_commit
from app.runtime.engine.inline import InlineJobEngine
from tests.factories import jpeg_bytes
from tests.factories.protocols import (
    MakeFailureSettings,
    MakeFile,
    MakeModel,
    MakePrinter,
    MakePrintJob,
)


@dataclass
class Workshop:
    """Each camera's next answer, and the detector's next score."""

    cameras: dict[int, Exception | None] = field(default_factory=dict)
    score: float = 0.0
    detector_error: Exception | None = None
    photographed: list[int] = field(default_factory=list)
    inspected: int = 0


@pytest.fixture
def workshop(monkeypatch: pytest.MonkeyPatch) -> Workshop:
    state = Workshop()

    async def capture(printer_id: int) -> Frame | None:
        state.photographed.append(printer_id)
        if printer_id not in state.cameras:
            return Frame(jpeg_bytes(), "image/jpeg", utcnow())
        answer = state.cameras[printer_id]
        if answer is None:
            return None
        raise answer

    async def inspect(_detector: Detector, _photo: DetectorPhoto) -> float:
        state.inspected += 1
        if state.detector_error is not None:
            raise state.detector_error
        return state.score

    monkeypatch.setattr(camera_frames, "capture_primary_frame", capture)
    monkeypatch.setattr(detector, "inspect", inspect)
    return state


type StartPrint = Callable[..., PrintJob]


@pytest.fixture
def start_print(
    make_model: MakeModel, make_file: MakeFile, make_print_job: MakePrintJob
) -> StartPrint:
    def start(
        printer: Printer, state: PrintJobState = PrintJobState.PRINTING
    ) -> PrintJob:
        return make_print_job(make_file(make_model()), printer=printer, state=state)

    return start


@pytest.fixture
def watched_printer(
    make_printer: MakePrinter, make_failure_settings: MakeFailureSettings
) -> Printer:
    printer = make_printer("Voron")
    make_failure_settings(printer)
    return printer


type RunPasses = Callable[..., None]


@pytest.fixture
def run_passes(db_session: Session, work_engine: InlineJobEngine) -> RunPasses:
    """Run the Job as often as asked, with ``apart_s`` going by before each."""

    def run(times: int = 1, *, apart_s: float = 15) -> None:
        for _ in range(times):
            gone = timedelta(seconds=apart_s)
            for watch in db_session.exec(select(PrintFailureWatch)):
                watch.due_at -= gone
                if watch.observed_at is not None:
                    watch.observed_at -= gone
            nudge_after_commit(db_session, JobKind.PRINTING_FAILURE_WATCH)
            db_session.commit()
            work_engine.drain()
            db_session.expire_all()

    return run


@pytest.fixture
def alerts_of(db_session: Session) -> Callable[[PrintJob], list[PrintFailureAlert]]:
    def read(job: PrintJob) -> list[PrintFailureAlert]:
        db_session.expire_all()
        return list(
            db_session.exec(
                select(PrintFailureAlert)
                .where(PrintFailureAlert.job_id == job.id)
                .order_by(col(PrintFailureAlert.id))
            )
        )

    return read
