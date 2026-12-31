"""Observable event-loop progress while synchronous request I/O is blocked."""

import asyncio
import threading

import pytest
import pytest_asyncio

from app.db.models import File, FileType
from app.modules.storage.artifact_content import ArtifactHandle
from app.modules.storage.storage_backend.runtime import get_backend
from tests.fixtures.three_mf_projects import build_sliced_project


def _runs_the_event_loop() -> bool:
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return False
    return True


@pytest.fixture
def reads_on_the_loop(monkeypatch: pytest.MonkeyPatch) -> list[bool]:
    """One entry per opened Artifact: whether an event loop was held up by it."""
    reads: list[bool] = []
    materialize = ArtifactHandle.materialize

    def record(handle: ArtifactHandle, **options):
        reads.append(_runs_the_event_loop())
        return materialize(handle, **options)

    monkeypatch.setattr(ArtifactHandle, "materialize", record)
    return reads


@pytest.fixture
def sliced_container(local_storage, make_model, make_file) -> File:
    """A stored container whose only plate is number 10."""
    content = build_sliced_project(plate_numbers=(10,))
    key = "sliced/part.gcode.3mf"
    get_backend().write_bytes(content, key)
    return make_file(
        make_model("Sliced part"),
        filename="part.gcode.3mf",
        file_type=FileType.GCODE,
        path=key,
        size_bytes=len(content),
    )


@pytest_asyncio.fixture
async def loop_handshake():
    loop = asyncio.get_running_loop()
    progressed = threading.Event()
    observations: list[bool] = []

    def wait_for_loop() -> None:
        progressed.clear()
        loop.call_soon_threadsafe(progressed.set)
        observations.append(progressed.wait(timeout=1.0))

    return wait_for_loop, observations
