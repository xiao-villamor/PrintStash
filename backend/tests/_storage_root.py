"""The storage root of a test run that has no xdist worker to name it."""

import atexit
import shutil
import tempfile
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
