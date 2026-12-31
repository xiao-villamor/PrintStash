"""The storage root each test process owns."""

import atexit
import shutil
import tempfile
from collections.abc import MutableMapping
from pathlib import Path

ASSIGNED_ROOT = "PRINTSTASH_TEST_STORAGE_ROOT"
"""Set by `scripts/warm_pytest.py` for a run whose settings already name their root."""

_OVERRIDES = (
    "VAULT_DATA_DIR",
    "VAULT_THUMB_DIR",
    "VAULT_STAGING_DIR",
    "VAULT_BACKUP_DIR",
    "VAULT_ARTIFACT_CACHE_ROOT",
    "VAULT_EMBEDDING_CACHE_DIR",
    "VAULT_FAILURE_MODEL_DIR",
    "VAULT_SECRETS_KEY_FILE",
    "VAULT_DB_URL",
)


def owned_storage_root(shared: Path, environment: MutableMapping[str, str]) -> Path:
    """Allocate a fresh directory even when xdist restarts a worker.

    Every test empties its storage root. Only remove the directory this
    process created, regardless of earlier runs or reused worker names.
    """
    if assigned := environment.pop(ASSIGNED_ROOT, None):
        root = Path(assigned)
        root.mkdir(parents=True)
    else:
        shared.mkdir(parents=True, exist_ok=True)
        prefix = "worker-" if environment.get("PYTEST_XDIST_WORKER") else "serial-"
        root = Path(tempfile.mkdtemp(prefix=prefix, dir=shared))
    atexit.register(shutil.rmtree, root, ignore_errors=True)
    return root


def isolate_settings(environment: MutableMapping[str, str], root: Path) -> None:
    """Point every app path below `root`, before `app.core.config` reads them."""
    environment["VAULT_DATA_ROOT"] = str(root)
    environment["VAULT_PRINTER_DISCOVERY_NETWORK"] = "off"
    for name in _OVERRIDES:
        environment.pop(name, None)
