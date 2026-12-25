"""The storage root each test process owns."""

import atexit
import shutil
import tempfile
from collections.abc import Mapping
from pathlib import Path


def owned_storage_root(shared: Path, environment: Mapping[str, str]) -> Path:
    """Allocate a fresh directory even when xdist restarts a worker.

    Every test empties its storage root. Only remove the directory this
    process created, regardless of earlier runs or reused worker names.
    """
    shared.mkdir(parents=True, exist_ok=True)
    prefix = "worker-" if environment.get("PYTEST_XDIST_WORKER") else "serial-"
    root = Path(tempfile.mkdtemp(prefix=prefix, dir=shared))
    atexit.register(shutil.rmtree, root, ignore_errors=True)
    return root
