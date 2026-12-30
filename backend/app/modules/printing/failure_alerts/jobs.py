"""The recurring Job that photographs watched prints and asks the detector."""

import asyncio
from collections.abc import Sequence
from itertools import batched

from app.core.logging import get_logger
from app.core.time import utcnow
from app.db.models import JobKind, LaneName, PrintPhotoKind
from app.db.models.failure_alerts import DetectorProblem, WatchProblem
from app.db.session import get_session_factory
from app.db.transactions import begin_write
from app.modules.printing import camera_frames, print_photos
from app.modules.printing.camera_media.frames import Frame
from app.modules.printing.camera_media.network import CameraUnavailable
from app.modules.printing.failure_alerts import detector, watches
from app.modules.printing.failure_alerts.detector import (
    Detector,
    DetectorError,
    UnreadablePhoto,
)
from app.modules.printing.failure_alerts.model import jobs as model_jobs
from app.modules.printing.failure_alerts.model.process import model_process
from app.modules.printing.failure_alerts.photos import DetectorPhoto
from app.modules.printing.failure_alerts.smoothing import photo_score
from app.modules.printing.failure_alerts.watches import (
    DuePrint,
    InstalledModel,
    Missed,
    Seen,
)
from app.modules.work.async_steps import run_async
from app.modules.work.contracts import JobContext, JobDefinition, Step

logger = get_logger(__name__)

CAMERAS_AT_ONCE = 4
CAMERA_BUSY = "camera_busy"


class _CameraBusy:
    """Another reader held the camera for this photo."""


type _Outcome = tuple[Seen, Frame] | Missed | _CameraBusy


async def _score(target: Detector | InstalledModel, photo: DetectorPhoto) -> float:
    if isinstance(target, InstalledModel):
        found = await asyncio.to_thread(model_process.confidences, photo.data)
        return photo_score(found)
    return await detector.inspect(target, photo)


class _Inspector:
    """Photographs prints together and asks the detector about one at a time.

    The detector handles one photo at a time anyway, so waiting here keeps its
    queue out of each request's timeout. Once it fails, the other prints of the
    pass share the answer instead of each waiting for it to fail again.
    """

    def __init__(self, target: Detector | InstalledModel) -> None:
        self._target = target
        self._turn = asyncio.Lock()
        self._problem: DetectorProblem | None = None

    async def look(self, item: DuePrint) -> _Outcome:
        try:
            frame = await camera_frames.capture_primary_frame(item.printer_id)
        except CameraUnavailable as error:
            if str(error) == CAMERA_BUSY:
                return _CameraBusy()
            return Missed(WatchProblem.CAMERA_UNAVAILABLE)
        if frame is None:
            return Missed(WatchProblem.NO_CAMERA)
        async with self._turn:
            if self._problem is None:
                try:
                    score = await _score(
                        self._target, DetectorPhoto(frame.data, frame.media_type)
                    )
                    return Seen(score, frame.captured_at), frame
                except UnreadablePhoto:
                    return Missed(WatchProblem.CAMERA_UNAVAILABLE)
                except DetectorError as error:
                    self._problem = error.problem
            return Missed(WatchProblem.DETECTOR_UNAVAILABLE, self._problem)

    async def look_at(self, items: Sequence[DuePrint]) -> list[_Outcome]:
        return await asyncio.gather(*(self.look(item) for item in items))


def _keep_photo(job_id: int, frame: Frame) -> int | None:
    """An alert without its photo is still an alert."""
    try:
        return print_photos.store_print_photo(job_id, PrintPhotoKind.ALERT, frame).id
    except Exception:  # noqa: BLE001
        logger.warning("alert photo not kept job_id=%s", job_id, exc_info=True)
        return None


def _record(item: DuePrint, outcome: _Outcome) -> bool:
    now = utcnow()
    with get_session_factory().scoped_session() as session:
        begin_write(session, immediate=True)
        match outcome:
            case _CameraBusy():
                watches.retry_soon(session, item.job_id, now=now)
                frame = None
            case Missed():
                watches.record_missed(session, item.job_id, outcome, now=now)
                frame = None
            case (seen, photo):
                suspicious = watches.record_seen(session, item.job_id, seen, now=now)
                frame = photo if suspicious else None
        session.commit()
    if frame is None:
        return False
    photo_id = _keep_photo(item.job_id, frame)
    with get_session_factory().scoped_session() as session:
        begin_write(session, immediate=True)
        alert = watches.raise_alert(session, item.job_id, photo_id=photo_id, now=now)
        session.commit()
        return alert is not None


def _watch(ctx: JobContext) -> None:
    with get_session_factory().scoped_session() as session:
        begin_write(session, immediate=True)
        plan = watches.plan_pass(session, now=utcnow())
        nothing_watched = watches.nothing_watched(session)
        session.commit()
    if nothing_watched:
        model_process.close()
    if plan is None or not plan.prints:
        return
    inspector = _Inspector(plan.detector)
    alerts = 0
    for items in batched(plan.prints, CAMERAS_AT_ONCE, strict=False):
        if ctx.cancelled():
            return
        outcomes = run_async(inspector.look_at(items))
        alerts += sum(map(_record, items, outcomes, strict=True))
    ctx.update(result={"prints": len(plan.prints), "alerts": alerts})


def definitions() -> list[JobDefinition]:
    return [
        JobDefinition(
            name=JobKind.PRINTING_FAILURE_WATCH,
            lane=LaneName.NETWORK,
            label="Failure alerts",
            source=watches.WatchSource(),
            steps=(Step("printing.failure_watch.look", _watch),),
            drain=True,
            survives_restore=False,
        ),
        model_jobs.definition(),
    ]
