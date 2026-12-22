"""The storage root each test process owns."""

import atexit
import shutil
import tempfile
from collections.abc import Mapping
from pathlib import Path


def private_storage_root(shared: Path) -> Path:
    """A root of this run's own under *shared*, removed when it ends.

    Every test empties its storage root, so two runs sharing one would delete
    each other's files.
    """
    shared.mkdir(parents=True, exist_ok=True)
    root = Path(tempfile.mkdtemp(prefix="serial-", dir=shared))
    atexit.register(shutil.rmtree, root, ignore_errors=True)
    return root


def owned_storage_root(shared: Path, environment: Mapping[str, str]) -> Path:
    """The root under *shared* that belongs to this process alone.

    Workers of one run are told apart by name and runs by their UID, because two
    concurrent runs both have a gw0. A run without xdist has neither.
    """
    worker = environment.get("PYTEST_XDIST_WORKER")
    if not worker:
        return private_storage_root(shared)
    return shared / f"{environment.get('PYTEST_XDIST_TESTRUNUID') or 'xdist'}-{worker}"
