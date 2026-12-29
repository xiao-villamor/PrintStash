"""Run the model in a process of its own, so its failure is never PrintStash's.

One process holds the model while prints are watched. It has a fixed memory
ceiling; when it runs out, hangs or crashes, that photo has no answer and the
next one starts a new process.
"""

import json
import os
import subprocess
import threading
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from app import __file__ as application_file
from app.db.models.failure_alerts import DetectorProblem
from app.modules.media.worker_bootstrap import (
    RESOURCE_EXIT,
    WorkerLifecycle,
    command,
    reap_descendants,
    terminate_worker,
)
from app.modules.printing.failure_alerts.detector import DetectorError, UnreadablePhoto
from app.modules.printing.failure_alerts.model import release

MEMORY_BYTES = 1024**3
ANSWER_TIMEOUT_S = 60.0
_KILLED = -9
_LEFT_IDLE = 0


class _Answer(BaseModel):
    model_config = ConfigDict(extra="forbid")

    confidences: list[float] = Field(default_factory=list)
    unreadable: bool = False


class _LeftIdle(Exception):
    """The process had just left on its own; the photo was not looked at."""


def _spawn(model: Path) -> subprocess.Popen[bytes]:
    return subprocess.Popen(
        command(
            "app.modules.printing.failure_alerts.model.worker",
            [str(model)],
            MEMORY_BYTES,
        ),
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        env=os.environ | {"OMP_NUM_THREADS": "1", "OPENBLAS_NUM_THREADS": "1"},
        cwd=Path(application_file).resolve().parent.parent,
        start_new_session=True,
    )


def _exchange(process: subprocess.Popen[bytes], photo: bytes) -> bytes:
    """Send one photo and read its answer, or raise why there is none."""
    assert process.stdin is not None and process.stdout is not None
    late = threading.Event()

    def give_up() -> None:
        late.set()
        terminate_worker(process, WorkerLifecycle.GUARDED)

    deadline = threading.Timer(ANSWER_TIMEOUT_S, give_up)
    deadline.start()
    try:
        try:
            process.stdin.write(len(photo).to_bytes(4, "big") + photo)
            process.stdin.flush()
        except BrokenPipeError:
            line = b""
        else:
            line = process.stdout.readline()
        if line.endswith(b"\n"):
            return line
        status = process.wait()
    finally:
        deadline.cancel()
    if late.is_set():
        raise DetectorError(DetectorProblem.TIMEOUT)
    if status == _LEFT_IDLE:
        raise _LeftIdle
    if status in (_KILLED, RESOURCE_EXIT):
        raise DetectorError(DetectorProblem.OUT_OF_MEMORY)
    raise DetectorError(DetectorProblem.MODEL_FAILED)


class ModelProcess:
    """At most one child, started by the first photo and shared by the rest."""

    def __init__(self) -> None:
        self._turn = threading.Lock()
        self._child: tuple[Path, subprocess.Popen[bytes]] | None = None

    def _stop(self) -> None:
        if self._child is None:
            return
        _, process = self._child
        self._child = None
        if process.poll() is None:
            terminate_worker(process, WorkerLifecycle.GUARDED)
        process.wait()
        reap_descendants(process.pid)
        for stream in (process.stdin, process.stdout):
            if stream is not None:
                try:
                    stream.close()
                except BrokenPipeError:
                    continue

    def _ready(self, model: Path) -> subprocess.Popen[bytes]:
        if self._child is not None:
            path, process = self._child
            if path == model and process.poll() is None:
                return process
            self._stop()
        process = _spawn(model)
        self._child = (model, process)
        return process

    def _look(self, model: Path, photo: bytes) -> bytes:
        try:
            return _exchange(self._ready(model), photo)
        except BaseException:
            self._stop()
            raise

    def confidences(self, photo: bytes) -> list[float]:
        """How sure the model is of each failure it sees in ``photo``."""
        model = release.current()
        with self._turn:
            if not model.installed:
                raise DetectorError(DetectorProblem.MODEL_MISSING)
            try:
                line = self._look(model.path, photo)
            except _LeftIdle:
                line = self._look(model.path, photo)
        try:
            answer = _Answer.model_validate(json.loads(line))
        except ValidationError, ValueError:
            raise DetectorError(DetectorProblem.MODEL_FAILED) from None
        if answer.unreadable:
            raise UnreadablePhoto
        return answer.confidences

    def close(self) -> None:
        with self._turn:
            self._stop()


model_process = ModelProcess()
