"""How long each phase of a mesh pass takes in the main process."""

from __future__ import annotations

import json
import time
from collections.abc import Generator
from contextlib import contextmanager

from app.core.logging import get_logger

logger = get_logger(__name__)


class ProducePhases:
    """Main-process time of one mesh produce step, by phase (audit B2).

    The worker's own time and the memory-admission wait are logged by native
    supervision under the same Job; what remains of the step is this process's
    preparation, publication and cleanup, which these phases name.
    """

    def __init__(self) -> None:
        self._started = time.monotonic_ns()
        self.ns: dict[str, int] = {}

    @contextmanager
    def phase(self, name: str) -> Generator[None]:
        started = time.monotonic_ns()
        try:
            yield
        finally:
            self.ns[name] = self.ns.get(name, 0) + time.monotonic_ns() - started

    def log(self, file_id: int) -> None:
        from app.core.execution_scope import current_execution

        execution = current_execution()
        logger.info(
            "mesh_produce %s",
            json.dumps(
                {
                    "version": 1,
                    "job_id": execution.job_id if execution is not None else None,
                    "job_execution_id": execution.execution_id
                    if execution is not None
                    else None,
                    "file_id": file_id,
                    "total_ns": time.monotonic_ns() - self._started,
                    "phases_ns": self.ns,
                },
                separators=(",", ":"),
            ),
        )
